#!/usr/bin/env python3
"""
PatchPal Sandbox - Run PatchPal in isolated Docker/Podman container

Provides sandboxed execution for both interactive and autopilot modes.

Usage:
    patchpal-sandbox --model openai/gpt-5.2-codex
    patchpal-sandbox --env-file .env -- autopilot --prompt "Fix the bug"
    patchpal-sandbox --host-network -- --model ollama_chat/llama3.1
"""

import argparse
import getpass
import os
import re
import shutil
import subprocess
import sys

# Capabilities dropped before the agent starts with --restrict-network. This
# includes CAP_NET_ADMIN (iptables) and CAP_SYS_ADMIN (mount/umount), plus the
# rest of what rootless Podman's --privileged adds beyond the container
# runtime's defaults. Dropping a capability that isn't held is a no-op, so this
# works whether the container has --cap-add=NET_ADMIN or --privileged. (Keeping
# a fixed list with "-all,+..." would fail where a listed capability, such as
# mknod on Podman, isn't granted.)
AGENT_DROPPED_CAPS = ",".join(
    "-" + cap
    for cap in (
        "net_admin",
        "net_raw",
        "sys_admin",
        "sys_module",
        "sys_rawio",
        "sys_ptrace",
        "sys_boot",
        "sys_time",
        "sys_pacct",
        "sys_nice",
        "sys_resource",
        "sys_tty_config",
        "mac_admin",
        "mac_override",
        "syslog",
        "dac_read_search",
        "linux_immutable",
        "ipc_lock",
        "lease",
        "wake_alarm",
        "block_suspend",
        "perfmon",
        "bpf",
        "checkpoint_restore",
    )
)


def load_env_file(env_file):
    """Load environment variables from .env file.

    Returns:
        set: Keys of the environment variables that were loaded from the file.
    """
    if not os.path.exists(env_file):
        print(f"❌ Error: .env file not found: {env_file}", file=sys.stderr)
        sys.exit(1)

    loaded_keys = set()

    with open(env_file, "r") as f:
        for line in f:
            line = line.strip()
            # Skip comments and empty lines
            if not line or line.startswith("#"):
                continue

            # Parse KEY=VALUE
            if "=" in line:
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()

                # Remove quotes if present
                if value.startswith('"') and value.endswith('"'):
                    value = value[1:-1]
                elif value.startswith("'") and value.endswith("'"):
                    value = value[1:-1]

                os.environ[key] = value
                loaded_keys.add(key)

    return loaded_keys


def detect_runtime():
    """Detect container runtime (podman or docker)."""
    if shutil.which("podman"):
        return "podman"
    elif shutil.which("docker"):
        return "docker"
    else:
        return None


def ensure_podman_machine(runtime):
    """Ensure Podman machine is running (macOS/Windows only)."""
    if runtime != "podman":
        return

    # Check if we're on Linux/WSL (no machine needed)
    try:
        result = subprocess.run(
            ["podman", "machine", "list"], capture_output=True, text=True, check=False
        )

        # If machine list is empty or command fails, we're on Linux (no machines)
        if result.returncode != 0 or not result.stdout.strip():
            return

        # Parse machine list to see if any are running
        lines = result.stdout.strip().split("\n")[1:]  # Skip header
        if not lines or not any(line for line in lines if line.strip()):
            return  # No machines (Linux/WSL)

        # Check if any machine is running
        running = any("running" in line.lower() for line in lines)

        if not running:
            print("Starting Podman machine...")
            subprocess.run(["podman", "machine", "start"], check=True)
    except Exception:
        # If anything fails, assume we don't need machines (Linux)
        pass


def is_interactive_command(patchpal_args):
    """Detect if running a non-interactive command."""
    if not patchpal_args:
        return True

    # Check for non-interactive flags
    for arg in patchpal_args:
        if arg in ["--version", "-v", "--help", "-h"]:
            return False

    # Check for autopilot
    # NOTE: Only patchpal_args[0] is checked (not a scan of the whole list) by
    # design. The "--" convention guarantees everything after it is passed to
    # patchpal, and the autopilot subcommand, when present, is always the first
    # of those args (e.g. `... -- autopilot --prompt-file task.md`). A later
    # occurrence of the word "autopilot" would be a value/argument, not the
    # subcommand, so it must not flip interactivity. Do not "fix" this into a
    # full-list scan.
    if patchpal_args[0] in ["autopilot", "patchpal-autopilot"]:
        return False

    return True


def parse_allowed_url(url):
    """Split an allowed URL into (hostname, port) for the firewall.

    The port defaults to 443 for https and 80 for http. A URL without a scheme is
    treated as https. An explicit port (e.g., http://host.containers.internal:11434
    for a local Ollama server) is kept, so non-HTTPS endpoints can be allowed.

    Returns:
        tuple: (hostname, port), or (None, None) if the URL has no valid hostname or port
    """
    from urllib.parse import urlsplit

    if "://" not in url:
        url = f"https://{url}"
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None, None
    hostname = parts.hostname
    if not hostname:
        return None, None
    if port is None:
        port = 80 if parts.scheme == "http" else 443
    return hostname, port


def detect_llm_endpoints_from_env():
    """Detect LLM provider API endpoints from environment variables.

    Returns:
        list: List of detected endpoint URLs
    """
    detected_urls = []

    # Standard LLM provider API endpoints
    standard_endpoints = {
        "OPENAI_API_KEY": "https://api.openai.com",
        "ANTHROPIC_API_KEY": "https://api.anthropic.com",
        # Google Gemini: LiteLLM commonly uses GEMINI_API_KEY; GOOGLE_API_KEY is
        # also supported. Both map to the same generative language endpoint.
        "GEMINI_API_KEY": "https://generativelanguage.googleapis.com",
        "GOOGLE_API_KEY": "https://generativelanguage.googleapis.com",
        "GROQ_API_KEY": "https://api.groq.com",
        "COHERE_API_KEY": "https://api.cohere.ai",
        "TOGETHER_API_KEY": "https://api.together.xyz",
        "REPLICATE_API_TOKEN": "https://api.replicate.com",
    }

    # Check for standard endpoints (if API key is set, add default URL)
    for env_var, default_url in standard_endpoints.items():
        if os.environ.get(env_var):
            detected_urls.append(default_url)

    # Check for custom endpoint URLs (these override defaults)
    custom_endpoint_vars = [
        "OPENAI_BASE_URL",
        "OPENAI_API_BASE",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_API_BASE",
        "AWS_BEDROCK_ENDPOINT",
        "AWS_ENDPOINT_URL_BEDROCK_RUNTIME",
        "AWS_ENDPOINT_URL_BEDROCK",  # Control plane endpoint
        "AWS_ENDPOINT_URL",
        "AWS_BEDROCK_RUNTIME_ENDPOINT",
        "AZURE_OPENAI_ENDPOINT",
        "AZURE_API_BASE",
        "GOOGLE_API_BASE",
        "GROQ_API_BASE",
        "COHERE_API_BASE",
        "TOGETHER_API_BASE",
        "REPLICATE_API_BASE",
        "HUGGINGFACE_API_BASE",
        # Local servers (e.g., OLLAMA_API_BASE=http://host.containers.internal:11434)
        "OLLAMA_API_BASE",
        "HOSTED_VLLM_API_BASE",
    ]

    for env_var in custom_endpoint_vars:
        value = os.environ.get(env_var)
        if value:
            # Ensure it's a valid URL
            if value.startswith("http://") or value.startswith("https://"):
                detected_urls.append(value)

                # CRITICAL FIX: For Bedrock VPC endpoints, derive control plane endpoint
                # Scenario: User has VPC endpoint for runtime API (e.g., AWS GovCloud private network)
                # Problem: Model capability detection needs control plane API (get_inference_profile)
                #          but boto3 doesn't automatically derive control plane from runtime endpoint
                # VPC endpoint pattern:
                #   Runtime:        vpce-{id}.bedrock-runtime.{region}.vpce.amazonaws.com
                #   Control plane:  vpce-{id}.bedrock.{region}.vpce.amazonaws.com
                # Without this, capability detection hangs trying to reach public control plane endpoint
                if "bedrock-runtime" in value and ".vpce.amazonaws.com" in value:
                    control_plane_url = value.replace("bedrock-runtime", "bedrock")
                    detected_urls.append(control_plane_url)
            else:
                # Assume https if no protocol specified
                detected_urls.append(f"https://{value}")

    # AWS Bedrock: Check for region-based endpoints
    # Check multiple region variables in order of precedence (matching function_calling.py)
    aws_region = (
        os.environ.get("AWS_BEDROCK_REGION")
        or os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or os.environ.get("AWS_REGION_NAME")  # LiteLLM-specific
    )
    if aws_region and (
        os.environ.get("AWS_ACCESS_KEY_ID")
        or os.environ.get("AWS_SECRET_ACCESS_KEY")
        # SSO/ADFS profiles (created via `aws configure sso`) authenticate via a
        # named profile and a cached SSO token instead of static access keys.
        # In that case AWS_PROFILE is set but AWS_ACCESS_KEY_ID is not, so detect
        # it here too — otherwise Bedrock endpoints would be omitted from the
        # firewall allowlist and traffic would be blocked.
        or os.environ.get("AWS_PROFILE")
    ):
        # Add Bedrock endpoints for the region
        # Support both GovCloud and standard regions
        # Also support AWS China regions

        # IMPORTANT: boto3 uses standard endpoint names by default, even in GovCloud
        # Only use -fips suffix if AWS_USE_FIPS_ENDPOINT=true is explicitly set
        # Scenario 1: Standard GovCloud → bedrock.us-gov-east-1.amazonaws.com (boto3 default)
        # Scenario 2: FIPS required → bedrock-fips.us-gov-east-1.amazonaws.com (explicit opt-in)
        use_fips = os.environ.get("AWS_USE_FIPS_ENDPOINT", "").lower() == "true"

        if "gov" in aws_region:
            # GovCloud regions
            # Add both runtime (for LLM inference) and control plane (for model capability detection)
            if use_fips:
                # FIPS endpoints (only when explicitly requested via AWS_USE_FIPS_ENDPOINT=true)
                detected_urls.append(f"https://bedrock-runtime-fips.{aws_region}.amazonaws.com")
                detected_urls.append(f"https://bedrock-fips.{aws_region}.amazonaws.com")
            else:
                # Standard GovCloud endpoints (boto3 default behavior)
                # This is what boto3 uses unless FIPS is explicitly configured
                detected_urls.append(f"https://bedrock-runtime.{aws_region}.amazonaws.com")
                detected_urls.append(f"https://bedrock.{aws_region}.amazonaws.com")
        elif "cn-" in aws_region:
            # AWS China regions use .amazonaws.com.cn domain
            detected_urls.append(f"https://bedrock-runtime.{aws_region}.amazonaws.com.cn")
            detected_urls.append(f"https://bedrock.{aws_region}.amazonaws.com.cn")
        else:
            # Standard commercial regions (us-east-1, eu-west-1, etc.)
            # Add both runtime (for LLM inference) and control plane (for model capability detection)
            detected_urls.append(f"https://bedrock-runtime.{aws_region}.amazonaws.com")
            detected_urls.append(f"https://bedrock.{aws_region}.amazonaws.com")

    # Azure OpenAI: Extract from resource name if AZURE_OPENAI_KEY is set
    azure_key = os.environ.get("AZURE_OPENAI_KEY") or os.environ.get("AZURE_API_KEY")
    if azure_key:
        # Try to get resource name from various env vars
        azure_resource = None
        for var in ["AZURE_OPENAI_RESOURCE", "AZURE_RESOURCE_NAME"]:
            azure_resource = os.environ.get(var)
            if azure_resource:
                break

        if azure_resource:
            detected_urls.append(f"https://{azure_resource}.openai.azure.com")

    # Deduplicate URLs
    return list(set(detected_urls))


def build_network_restriction_script(
    allowed_urls, test_mode=False, block_dns_exfil=True, allow_weak_dns_filter=None
):
    """Build bash script to configure iptables firewall for network restrictions.

    Args:
        allowed_urls: List of allowed URL endpoints
        test_mode: Whether to test restrictions and exit
        block_dns_exfil: Whether to block DNS record types used for exfiltration (default: True)
                        Blocks TXT, NULL, SRV records and large DNS queries
        allow_weak_dns_filter: What to do if the kernel lacks the iptables "string"/"length"
                        matches the DNS-exfiltration rules need (e.g., stock WSL2). False:
                        the script exits with an error. True: it skips just those rules
                        with a warning. None (default): use
                        PATCHPAL_SANDBOX_ALLOW_WEAK_DNS_FILTER.
    """
    if allow_weak_dns_filter is None:
        from patchpal.config import config

        allow_weak_dns_filter = config.SANDBOX_ALLOW_WEAK_DNS_FILTER
    script = """
echo "=== Pre-downloading required data (before network restrictions) ==="

# Try to pre-download tiktoken encodings (REQUIRED even for PatchPal 0.21.8+)
# LiteLLM still uses tiktoken internally for some models, and will try to download
# encodings from https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken
# If we don't pre-download before setting up the firewall, PatchPal will hang trying to
# download it after the firewall blocks the connection.
echo "Pre-downloading tiktoken encodings (required for LiteLLM)..."
python3 << 'PYTHON_EOF' 2>&1 || echo "⚠ Tiktoken pre-download failed"
try:
    import tiktoken
    import os
    os.environ['TIKTOKEN_CACHE_DIR'] = '/tmp/tiktoken_cache'
    enc = tiktoken.encoding_for_model("gpt-4")
    enc.encode("test")
    print("✓ Tiktoken encodings cached successfully")
except ImportError as e:
    print(f"⚠ Tiktoken not installed: {e}")
except Exception as e:
    print(f"⚠ Tiktoken cache failed: {e}")
PYTHON_EOF

# Pre-import litellm to trigger model cost map download
echo "Downloading LiteLLM model cost map..."
python3 -c "import litellm; print('✓ LiteLLM initialized')" 2>/dev/null || echo "⚠ LiteLLM initialization failed"

echo ""
echo "=== Setting up network restrictions ==="

# Process allowed URLs and resolve IPs. IPv4 and IPv6 addresses are kept apart: iptables
# only takes IPv4 and ip6tables only IPv6. (`getent hosts` returns whichever family the
# system prefers, which can be IPv6 only, e.g. on GitHub's runners.)
ALLOWED_IPS=""
ALLOWED_IPS6=""
"""

    # Add URL resolution for each allowed URL. Each resolved IP is paired with its
    # URL's port ("IP PORT" per line), so non-HTTPS endpoints like a local Ollama
    # server (port 11434) can be allowed alongside HTTPS APIs (port 443).
    for url in allowed_urls:
        hostname, port = parse_allowed_url(url)
        # Hostnames are interpolated into the shell script, so only allow safe characters
        if not hostname or not re.fullmatch(r"[A-Za-z0-9.\-]+", hostname):
            print(f"⚠️  Warning: Skipping invalid allowed URL: {url!r}", file=sys.stderr)
            continue
        script += f"""
# Resolve: {hostname} (port {port})
HOSTNAME="{hostname}"
echo "Resolving: $HOSTNAME"
IPS=$(getent ahostsv4 "$HOSTNAME" | awk '{{ print $1 }}' | sort -u || true)
# ahostsv6 also returns IPv4-mapped addresses (::ffff:a.b.c.d); those are covered above
IPS6=$(getent ahostsv6 "$HOSTNAME" | awk '{{ print $1 }}' | grep -v -i '^::ffff:' | sort -u || true)
if [ -z "$IPS$IPS6" ]; then
    echo "  WARNING: Could not resolve $HOSTNAME"
fi
if [ -n "$IPS" ]; then
    while read -r IP; do
        echo "  Resolved: $IP"
        ALLOWED_IPS="$ALLOWED_IPS$IP {port}"$'\\n'
    done <<< "$IPS"
fi
if [ -n "$IPS6" ]; then
    while read -r IP; do
        echo "  Resolved (IPv6): $IP"
        ALLOWED_IPS6="$ALLOWED_IPS6$IP {port}"$'\\n'
    done <<< "$IPS6"
fi
"""

    script += """
# Deduplicate IPs
ALL_ALLOWED_IPS=$(echo -e "$ALLOWED_IPS" | sort -u | grep -v '^$' || true)
ALL_ALLOWED_IPS6=$(echo -e "$ALLOWED_IPS6" | sort -u | grep -v '^$' || true)

# Install iptables if not available
if ! command -v iptables &> /dev/null; then
    echo "Installing iptables..."
    apt-get update -qq && apt-get install -y -qq iptables > /dev/null 2>&1
fi

# Configure iptables
echo "Configuring firewall rules..."

# Extract DNS resolver IP(s) from /etc/resolv.conf
# This locks DNS queries to only the container's configured resolver,
# preventing agents from directly querying attacker-controlled DNS servers
RESOLVER_IPS=$(grep '^nameserver' /etc/resolv.conf | awk '{print $2}')

if [ -z "$RESOLVER_IPS" ]; then
    echo "❌ ERROR: Could not detect DNS resolver from /etc/resolv.conf"
    echo "Cannot configure secure DNS filtering without a resolver"
    exit 1
fi
# IPv6 resolvers (with a ':') get ip6tables rules below
RESOLVER_IPS6=$(echo "$RESOLVER_IPS" | grep ':' || true)
RESOLVER_IPS=$(echo "$RESOLVER_IPS" | grep -v ':' || true)

# DNS exfiltration rules, for iptables (IPv4) or ip6tables (IPv6); see below
add_dns_exfil_rules() { :; }
"""

    # Add DNS exfiltration blocking if enabled
    if block_dns_exfil:
        script += """
# Block DNS record types used for data exfiltration (SECURITY ENHANCEMENT)
# This prevents DNS tunneling attacks that use TXT, NULL, or SRV records
# to encode and exfiltrate sensitive data through DNS queries
add_dns_exfil_rules() {
    local T="$1"

    # Block TXT records (type 16 = 0x0010)
    # TXT records can carry up to 255 bytes of arbitrary text per record
    # Commonly used for DNS tunneling due to large payload capacity
    $T -A OUTPUT -p udp --dport 53 -m string --hex-string "|00 10|" --algo bm -j LOG --log-prefix "BLOCKED-DNS-TXT: " --log-level 4
    $T -A OUTPUT -p udp --dport 53 -m string --hex-string "|00 10|" --algo bm -j DROP
    $T -A OUTPUT -p tcp --dport 53 -m string --hex-string "|00 10|" --algo bm -j LOG --log-prefix "BLOCKED-DNS-TXT: " --log-level 4
    $T -A OUTPUT -p tcp --dport 53 -m string --hex-string "|00 10|" --algo bm -j DROP

    # Block NULL records (type 10 = 0x000a)
    # NULL records are explicitly designed to carry arbitrary binary data
    # No legitimate use in normal DNS resolution
    $T -A OUTPUT -p udp --dport 53 -m string --hex-string "|00 0a|" --algo bm -j LOG --log-prefix "BLOCKED-DNS-NULL: " --log-level 4
    $T -A OUTPUT -p udp --dport 53 -m string --hex-string "|00 0a|" --algo bm -j DROP
    $T -A OUTPUT -p tcp --dport 53 -m string --hex-string "|00 0a|" --algo bm -j DROP

    # Block SRV records (type 33 = 0x0021)
    # Service records can be abused for tunneling
    $T -A OUTPUT -p udp --dport 53 -m string --hex-string "|00 21|" --algo bm -j LOG --log-prefix "BLOCKED-DNS-SRV: " --log-level 4
    $T -A OUTPUT -p udp --dport 53 -m string --hex-string "|00 21|" --algo bm -j DROP
    $T -A OUTPUT -p tcp --dport 53 -m string --hex-string "|00 21|" --algo bm -j DROP

    # Block large DNS queries (likely subdomain encoding for data exfiltration)
    # Normal DNS queries: 50-100 bytes
    # Queries with encoded data in subdomains: 200+ bytes
    # This catches attempts to encode data in long subdomain names
    $T -A OUTPUT -p udp --dport 53 -m length --length 150:65535 -j LOG --log-prefix "BLOCKED-DNS-LARGE: " --log-level 4
    $T -A OUTPUT -p udp --dport 53 -m length --length 150:65535 -j DROP
    $T -A OUTPUT -p tcp --dport 53 -m length --length 150:65535 -j DROP
}

# The rules above need the kernel's xt_string and xt_length matches. Some kernels leave
# them out (e.g., the stock WSL2 kernel), and the first rule would then fail with an
# unhelpful "RULE_APPEND failed". Try both in a scratch chain first.
dns_exfil_matches_supported() {
    local ok=0
    iptables -N PATCHPAL_PROBE > /dev/null 2>&1 || return 1
    iptables -A PATCHPAL_PROBE -p udp -m string --hex-string "|00 10|" --algo bm -j RETURN > /dev/null 2>&1 || ok=1
    iptables -A PATCHPAL_PROBE -p udp -m length --length 150:65535 -j RETURN > /dev/null 2>&1 || ok=1
    iptables -F PATCHPAL_PROBE > /dev/null 2>&1 || true
    iptables -X PATCHPAL_PROBE > /dev/null 2>&1 || true
    return $ok
}
"""
        script += f"""
ALLOW_WEAK_DNS_FILTER={1 if allow_weak_dns_filter else 0}
"""
        script += """
if dns_exfil_matches_supported; then
    echo "Blocking DNS record types used for data exfiltration..."
    add_dns_exfil_rules iptables
    echo "✓ DNS exfiltration protections active (TXT/NULL/SRV/LARGE queries blocked)"
elif [ "$ALLOW_WEAK_DNS_FILTER" = 1 ]; then
    add_dns_exfil_rules() { :; }
    echo "⚠️  WARNING: This kernel lacks the iptables 'string'/'length' matches"
    echo "   (CONFIG_NETFILTER_XT_MATCH_STRING / CONFIG_NETFILTER_XT_MATCH_LENGTH)."
    echo "   DNS-exfiltration rules are SKIPPED because PATCHPAL_SANDBOX_ALLOW_WEAK_DNS_FILTER"
    echo "   is set. The allowlist and default-drop still apply, but data could leak"
    echo "   through ordinary DNS lookups to a domain someone controls."
else
    echo "❌ ERROR: This kernel lacks the iptables 'string'/'length' matches"
    echo "   (CONFIG_NETFILTER_XT_MATCH_STRING / CONFIG_NETFILTER_XT_MATCH_LENGTH),"
    echo "   which the DNS-exfiltration rules need. The stock WSL2 kernel leaves them out."
    echo "   Options:"
    echo "     - Use a kernel with both options enabled (on WSL2: kernel= in .wslconfig)"
    echo "     - Set PATCHPAL_SANDBOX_ALLOW_WEAK_DNS_FILTER=true to run without just those"
    echo "       rules (the allowlist and default-drop still apply)"
    exit 1
fi
"""

    script += """
# Allow DNS ONLY to detected resolver IPs (SECURITY FIX)
# This prevents the OpenAI-style DNS tunneling attack where agents
# send DNS packets directly to attacker-controlled DNS servers
echo "Locking DNS queries to container's resolver(s):"
while IFS= read -r RESOLVER_IP; do
    if [ -n "$RESOLVER_IP" ]; then
        echo "  $RESOLVER_IP (DNS - A/AAAA records only)"
        iptables -A OUTPUT -d $RESOLVER_IP -p udp --dport 53 -j ACCEPT
        iptables -A OUTPUT -d $RESOLVER_IP -p tcp --dport 53 -j ACCEPT
    fi
done <<< "$RESOLVER_IPS"

# Allow localhost
iptables -A OUTPUT -d 127.0.0.1/8 -j ACCEPT

# Allow each resolved IP on its URL's port
if [ -n "$ALL_ALLOWED_IPS$ALL_ALLOWED_IPS6" ]; then
    echo "Allowed IPs:"
    while read -r IP PORT; do
        if [ -n "$IP" ]; then
            echo "  $IP (port $PORT)"
            iptables -A OUTPUT -d $IP -p tcp --dport $PORT -j ACCEPT
        fi
    done <<< "$ALL_ALLOWED_IPS"
else
    echo "⚠ WARNING: No URLs resolved - all external network access will be blocked"
fi

# Allow established connections (for responses)
iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT

# Log and drop everything else
iptables -A OUTPUT -j LOG --log-prefix "BLOCKED: " --log-level 4
iptables -A OUTPUT -j DROP

# IPv6 gets the same policy. iptables only covers IPv4, so without these rules any
# IPv6 traffic would bypass the allowlist.
HAS_IPV6=0
if [ -f /proc/net/if_inet6 ] && grep -qv ' lo$' /proc/net/if_inet6; then
    HAS_IPV6=1
fi
if command -v ip6tables > /dev/null 2>&1 && ip6tables -L OUTPUT -n > /dev/null 2>&1; then
    ip6tables -A OUTPUT -o lo -j ACCEPT
    if [ -n "$RESOLVER_IPS6" ]; then
        add_dns_exfil_rules ip6tables
        while IFS= read -r RESOLVER_IP; do
            if [ -n "$RESOLVER_IP" ]; then
                echo "  $RESOLVER_IP (DNS over IPv6 - A/AAAA records only)"
                ip6tables -A OUTPUT -d $RESOLVER_IP -p udp --dport 53 -j ACCEPT
                ip6tables -A OUTPUT -d $RESOLVER_IP -p tcp --dport 53 -j ACCEPT
            fi
        done <<< "$RESOLVER_IPS6"
    fi
    while read -r IP PORT; do
        if [ -n "$IP" ]; then
            echo "  $IP (port $PORT, IPv6)"
            ip6tables -A OUTPUT -d $IP -p tcp --dport $PORT -j ACCEPT
        fi
    done <<< "$ALL_ALLOWED_IPS6"
    ip6tables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
    ip6tables -A OUTPUT -j LOG --log-prefix "BLOCKED6: " --log-level 4 2> /dev/null || true
    ip6tables -A OUTPUT -j DROP
    echo "✓ IPv6 restricted the same way"
elif [ "$HAS_IPV6" = 1 ]; then
    echo "❌ ERROR: This container has IPv6, but ip6tables isn't usable, so IPv6 traffic"
    echo "can't be restricted. Refusing to continue with an incomplete firewall."
    exit 1
else
    echo "IPv6 isn't available in this container (nothing to restrict)"
fi

echo ""
echo "=== Firewall rules active ==="
iptables -L OUTPUT -n -v
ip6tables -L OUTPUT -n -v 2> /dev/null || true
echo ""
echo "Waiting for iptables rules to fully apply..."
sleep 1
echo "Network restrictions ready."
echo ""
"""

    # Add test mode if requested
    if test_mode:
        script += """
echo "=== Testing network restrictions ==="
echo ""

# Test 1: Blocked site (should fail)
echo "Test 1: Attempting to reach google.com (should be BLOCKED):"
if curl -m 5 -s https://google.com > /dev/null 2>&1; then
    echo "  ❌ FAILED: google.com was reachable (should be blocked)"
    exit 1
else
    echo "  ✓ PASSED: google.com blocked as expected"
fi
if [ "$HAS_IPV6" = 1 ]; then
    echo "Test 1b: Attempting to reach google.com over IPv6 (should be BLOCKED):"
    if curl -6 -m 5 -s https://google.com > /dev/null 2>&1; then
        echo "  ❌ FAILED: google.com was reachable over IPv6 (should be blocked)"
        exit 1
    else
        echo "  ✓ PASSED: IPv6 blocked as expected"
    fi
fi
echo ""

# Test 2: Allowed URLs (should succeed)
"""
        for url in allowed_urls:
            hostname, port = parse_allowed_url(url)
            if not hostname or not re.fullmatch(r"[A-Za-z0-9.\-]+", hostname):
                continue
            scheme = "https" if port == 443 else "http"
            target = f"{hostname}" if port in (80, 443) else f"{hostname}:{port}"
            script += f"""
echo "Test 2: Attempting to reach {target} (should be ALLOWED):"
if curl -m 10 -s -I {scheme}://{target} > /dev/null 2>&1; then
    echo "  ✓ PASSED: {target} accessible as expected"
else
    echo "  ⚠ WARNING: {target} not reachable (may be a network issue)"
fi
echo ""
"""

        script += """
# Test 3: Another blocked site
echo "Test 3: Attempting to reach github.com (should be BLOCKED):"
if curl -m 5 -s https://github.com > /dev/null 2>&1; then
    echo "  ❌ FAILED: github.com was reachable (should be blocked)"
    exit 1
else
    echo "  ✓ PASSED: github.com blocked as expected"
fi
echo ""

echo "=== All network restriction tests PASSED ==="
echo ""
"""

    return script


def build_container_args(sandbox_args, patchpal_args, env_file_keys=None):
    """Build container runtime arguments.

    Args:
        sandbox_args: Parsed sandbox CLI arguments
        patchpal_args: Arguments to pass through to patchpal
        env_file_keys: Set of env var names loaded from --env-file (if any).
                       These are forwarded into the container even though the
                       rest of the host environment is not (isolation mode).
    """
    env_file_keys = env_file_keys or set()
    runtime = detect_runtime()
    if not runtime:
        print("❌ Error: Neither Docker nor Podman found", file=sys.stderr)
        print("\nPlease install Docker or Podman:", file=sys.stderr)
        print("  - Docker: https://docs.docker.com/get-docker/", file=sys.stderr)
        print("  - Podman: https://podman.io/getting-started/installation", file=sys.stderr)
        sys.exit(1)

    ensure_podman_machine(runtime)

    # Detect model from patchpal args (used for display in the container startup script)
    model_name = None
    for i, arg in enumerate(patchpal_args):
        if arg == "--model" and i + 1 < len(patchpal_args):
            model_name = patchpal_args[i + 1]
            break

    # Base container arguments
    is_interactive = is_interactive_command(patchpal_args)
    container_args = [runtime, "run"]

    if is_interactive:
        container_args.extend(["-it"])
    else:
        container_args.extend(["-i"])

    container_args.extend(
        [
            "--rm",
            "--network",
            sandbox_args.network,
            "-v",
            f"{os.getcwd()}:/workspace",
            "-w",
            "/workspace",
        ]
    )

    # Add capabilities for network restrictions (iptables)
    if sandbox_args.restrict_network:
        # Check if running rootless podman
        needs_privileged = False
        if runtime == "podman":
            try:
                result = subprocess.run(
                    ["podman", "info"], capture_output=True, text=True, check=False
                )
                if "rootless: true" in result.stdout.lower():
                    needs_privileged = True
            except Exception:
                pass

        if needs_privileged:
            print("⚠️  Rootless Podman detected - using --privileged mode for iptables")
            container_args.extend(["--privileged"])
            # Only add --cgroup-manager on Linux (not supported on Windows/macOS Podman machines)
            try:
                # Check if we're on a Podman machine (macOS/Windows) vs native Linux
                machine_check = subprocess.run(
                    ["podman", "machine", "list"], capture_output=True, text=True, check=False
                )
                # If machine list works and shows machines, we're on macOS/Windows
                is_podman_machine = (
                    machine_check.returncode == 0
                    and machine_check.stdout.strip()
                    and len(machine_check.stdout.strip().split("\n")) > 1
                )

                if not is_podman_machine:
                    # Native Linux - add cgroup-manager flag
                    container_args.extend(["--cgroup-manager=cgroupfs"])
            except Exception:
                # If check fails, skip the flag (safer default)
                pass
        else:
            container_args.extend(["--cap-add=NET_ADMIN"])

    # Add resource limits if specified
    if sandbox_args.memory:
        container_args.extend(["--memory", sandbox_args.memory])
    if sandbox_args.cpus:
        container_args.extend(["--cpus", str(sandbox_args.cpus)])

    # Forward user-specified volume mounts (-v/--volume) and environment
    # variables (-e/--env). These are passed through verbatim to the container
    # runtime, mirroring docker/podman's own -v and -e semantics.
    for volume in getattr(sandbox_args, "volume", []) or []:
        container_args.extend(["-v", volume])
    for env_var in getattr(sandbox_args, "env", []) or []:
        container_args.extend(["-e", env_var])

    # Record the host user in the audit log. The container runs as root with no
    # USER set, so the log would otherwise say "unknown". A -e PATCHPAL_AUDIT_USER
    # or an exported PATCHPAL_AUDIT_USER (forwarded below) takes precedence.
    user_env = [e.split("=", 1)[0] for e in getattr(sandbox_args, "env", []) or []]
    if "PATCHPAL_AUDIT_USER" not in user_env and not os.environ.get("PATCHPAL_AUDIT_USER"):
        try:
            host_user = getpass.getuser()
        except Exception:
            host_user = None
        if host_user:
            container_args.extend(["-e", f"PATCHPAL_AUDIT_USER={host_user}"])

    # Containers have no display, so the browser tools' Chromium must run headless.
    # A -e PATCHPAL_BROWSER_HEADLESS or an exported value (forwarded below) wins.
    if "PATCHPAL_BROWSER_HEADLESS" not in user_env and not os.environ.get(
        "PATCHPAL_BROWSER_HEADLESS"
    ):
        container_args.extend(["-e", "PATCHPAL_BROWSER_HEADLESS=true"])

    # Pass through environment variables.
    # WITHOUT --env-file: pass through matching vars from the full host environment.
    # WITH --env-file: isolate from the host, but still forward the vars that were
    #                  explicitly loaded from the file itself (previously these were
    #                  loaded into os.environ but never forwarded into the container,
    #                  causing credentials in --env-file to be silently dropped).
    if not sandbox_args.env_file:
        # Pass through PATCHPAL_* environment variables
        for key, value in os.environ.items():
            if key.startswith("PATCHPAL_"):
                container_args.extend(["-e", f"{key}={value}"])

        # Pass through LLM provider environment variables
        provider_prefixes = [
            "OPENAI",
            "ANTHROPIC",
            "AWS",
            "AZURE",
            "GOOGLE",
            "GROQ",
            "COHERE",
            "HUGGINGFACE",
            "REPLICATE",
            "TOGETHER",
            "HOSTED_VLLM",  # e.g., HOSTED_VLLM_API_BASE, HOSTED_VLLM_API_KEY
        ]
        for key, value in os.environ.items():
            if any(key.startswith(prefix + "_") for prefix in provider_prefixes):
                container_args.extend(["-e", f"{key}={value}"])

        # Pass through OLLAMA_* environment variables (e.g., OLLAMA_API_BASE)
        # This allows you to set OLLAMA_API_BASE on the host to point to Ollama:
        #
        # For LOCAL Ollama on host machine:
        #   - Linux, WSL2, and Podman on Windows (with WSL mirrored networking):
        #     use --host-network and don't set OLLAMA_API_BASE
        #   - macOS/Windows Docker Desktop: export OLLAMA_API_BASE=http://host.docker.internal:11434
        #   - Podman with bridge networking: export OLLAMA_API_BASE=http://host.containers.internal:11434
        #     (only works if Ollama listens on an address the container can reach;
        #     not the case for Ollama on Windows with its default localhost-only setting)
        #
        # For REMOTE Ollama:
        #   export OLLAMA_API_BASE=http://192.168.1.100:11434
        #
        # The container will automatically receive OLLAMA_API_BASE environment variable.
        for key, value in os.environ.items():
            if key.startswith("OLLAMA_"):
                container_args.extend(["-e", f"{key}={value}"])
    else:
        # Isolated mode: only forward the specific vars loaded from --env-file
        for key in env_file_keys:
            value = os.environ.get(key)
            if value is not None:
                container_args.extend(["-e", f"{key}={value}"])

        # Always forward PATCHPAL_* environment variables even in isolated mode
        # These are configuration variables that control PatchPal behavior, not secrets
        # (e.g., PATCHPAL_AUTOPILOT_CONFIRMED, PATCHPAL_STREAM_OUTPUT, PATCHPAL_ENABLED_TOOLS)
        for key, value in os.environ.items():
            if key.startswith("PATCHPAL_") and key not in env_file_keys:
                container_args.extend(["-e", f"{key}={value}"])

    # Track mounted paths to avoid duplicates
    mounted_paths = set()

    # Mount ~/.patchpal if it exists.
    # SECURITY: Mounted read-only, with only the sandbox's repository folder
    # writable. The rest of ~/.patchpal holds things PatchPal runs or loads when
    # a session starts on the host: custom tools (tools/*.py are imported), MCP
    # servers (mcp-config.json commands are started), and skills. If the agent
    # could write there, code it planted from inside the container would run in
    # the user's next session outside it. A read-only parent also covers paths
    # that don't exist yet (the agent can't create tools/ itself).
    #
    # The working directory inside the container is always /workspace, so
    # PatchPal there keeps MEMORY.md, the audit log, history, and backups in
    # /root/.patchpal/repos/workspace. Back that with the host folder PatchPal
    # uses for this repository outside the sandbox (~/.patchpal/repos/<name of
    # the current directory>), so each repository keeps its own memory and log
    # in both modes. The "workspace" fallback covers starting from /, where the
    # name is empty (which would otherwise make all of repos/ writable).
    patchpal_dir = os.path.join(os.path.expanduser("~"), ".patchpal")
    if os.path.isdir(patchpal_dir):
        repo_name = os.path.basename(os.path.abspath(os.getcwd())) or "workspace"
        repo_dir = os.path.join(patchpal_dir, "repos", repo_name)
        os.makedirs(repo_dir, exist_ok=True)
        container_args.extend(["-v", f"{patchpal_dir}:/root/.patchpal:ro"])
        container_args.extend(["-v", f"{repo_dir}:/root/.patchpal/repos/workspace"])
        mounted_paths.add(patchpal_dir)

    # Mount ~/.aws if it exists (read-only).
    # Required for AWS SSO/ADFS authentication: credentials for a named profile
    # (created via `aws configure sso`) are resolved from ~/.aws/config, and the
    # short-lived SSO token is cached under ~/.aws/sso/cache/. Mounting this
    # directory lets boto3/LiteLLM inside the container resolve AWS_PROFILE just
    # as it would on the host. It also covers static shared-credential setups
    # (~/.aws/credentials). Mounted read-only; refresh the token on the host with
    # `aws sso login --profile <name>` when it expires.
    aws_dir = os.path.expanduser("~/.aws")
    if os.path.isdir(aws_dir) and aws_dir not in mounted_paths:
        container_args.extend(["-v", f"{aws_dir}:/root/.aws:ro"])
        mounted_paths.add(aws_dir)

    # Development mode: mount local patchpal source code
    dev_mode = False
    if sandbox_args.dev:
        # Check if we're in the patchpal repo (look for pyproject.toml or setup.py)
        repo_root = os.getcwd()
        if os.path.isfile(os.path.join(repo_root, "pyproject.toml")) or os.path.isfile(
            os.path.join(repo_root, "setup.py")
        ):
            # Mount the patchpal source directory
            container_args.extend(["-v", f"{repo_root}:/patchpal-dev"])
            dev_mode = True
            print("ℹ️  Development mode: Mounting local patchpal code from", repo_root)
        else:
            print(
                "⚠️  Warning: --dev flag used but not in patchpal repo root (no pyproject.toml or setup.py found)"
            )

    # Mount SSL certificates if they exist (Linux/WSL)
    ssl_cert_file = "/etc/ssl/certs/ca-certificates.crt"
    if os.path.isfile(ssl_cert_file):
        container_args.extend(["-v", f"{ssl_cert_file}:{ssl_cert_file}:ro"])
        mounted_paths.add(ssl_cert_file)
        # Set environment variables so Python's requests library uses the mounted cert
        if "SSL_CERT_FILE" not in os.environ:
            container_args.extend(["-e", f"SSL_CERT_FILE={ssl_cert_file}"])
        if "REQUESTS_CA_BUNDLE" not in os.environ:
            container_args.extend(["-e", f"REQUESTS_CA_BUNDLE={ssl_cert_file}"])

    ssl_cert_dir = "/usr/local/share/ca-certificates"
    if os.path.isdir(ssl_cert_dir) and os.listdir(ssl_cert_dir):
        container_args.extend(["-v", f"{ssl_cert_dir}:{ssl_cert_dir}:ro"])
        mounted_paths.add(ssl_cert_dir)

    # Mount SSL_CERT_FILE, REQUESTS_CA_BUNDLE, and CURL_CA_BUNDLE if set
    # Map host cert files to /tmp inside container since parent dirs may not exist
    cert_mapping = {}  # Track host path -> container path mappings
    for env_var in ["SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"]:
        cert_path = os.environ.get(env_var)
        if cert_path and os.path.isfile(cert_path):
            if cert_path not in cert_mapping:
                # First time seeing this cert file - mount it
                container_cert_path = f"/tmp/{os.path.basename(cert_path)}"
                container_args.extend(["-v", f"{cert_path}:{container_cert_path}:ro"])
                cert_mapping[cert_path] = container_cert_path
                mounted_paths.add(cert_path)

            # Always set the environment variable to point to the container path
            container_args.extend(["-e", f"{env_var}={cert_mapping[cert_path]}"])

    # Mount SSL_CERT_DIR if set and is a directory
    ssl_cert_dir_env = os.environ.get("SSL_CERT_DIR")
    if ssl_cert_dir_env and os.path.isdir(ssl_cert_dir_env):
        container_cert_dir = "/tmp/ssl-cert-dir"
        container_args.extend(["-v", f"{ssl_cert_dir_env}:{container_cert_dir}:ro"])
        container_args.extend(["-e", f"SSL_CERT_DIR={container_cert_dir}"])
        mounted_paths.add(ssl_cert_dir_env)

    # Add environment variables for network restrictions (must be before image)
    if sandbox_args.restrict_network:
        container_args.extend(["-e", "PATCHPAL_ENABLE_WEB=false"])
        container_args.extend(["-e", "PATCHPAL_ENABLE_MCP=false"])
        container_args.extend(["-e", "LITELLM_LOCAL_MODEL_COST_MAP=True"])
        container_args.extend(["-e", "PYTHONUNBUFFERED=1"])
        container_args.extend(["-e", "TIKTOKEN_CACHE_DIR=/tmp/tiktoken_cache"])

    # Add image
    container_args.append(sandbox_args.image)

    # If --shell flag is set, just run bash and return early
    if sandbox_args.shell:
        # Extract --model from patchpal args if provided and set as PATCHPAL_MODEL env var
        if patchpal_args:
            i = 0
            while i < len(patchpal_args):
                if patchpal_args[i] == "--model" and i + 1 < len(patchpal_args):
                    model = patchpal_args[i + 1]
                    # Insert env var before image
                    image_index = len(container_args) - 1
                    container_args.insert(image_index, f"PATCHPAL_MODEL={model}")
                    container_args.insert(image_index, "-e")
                    break
                i += 1
        container_args.append("bash")
        return container_args, runtime

    # Build patchpal command
    patchpal_cmd = "patchpal"
    patchpal_cmd_args = list(patchpal_args)

    if patchpal_args and patchpal_args[0] in ["autopilot", "patchpal-autopilot"]:
        patchpal_cmd = "patchpal-autopilot"
        patchpal_cmd_args = patchpal_args[1:]  # Remove subcommand

    # For network restrictions, extract model and pass as env var (matching launch-agent-sandbox)
    if sandbox_args.restrict_network:
        model_arg = None
        i = 0
        while i < len(patchpal_cmd_args):
            if patchpal_cmd_args[i] == "--model" and i + 1 < len(patchpal_cmd_args):
                model_arg = patchpal_cmd_args[i + 1]
                break
            i += 1

        # Pass model and AWS-related env vars (must add before image, so go back and insert)
        if model_arg:
            # Find where image was added and insert env vars before it
            image_index = len(container_args) - 1
            container_args.insert(image_index, f"MODEL={model_arg}")
            container_args.insert(image_index, "-e")

            # Also set AWS_BEDROCK_ENDPOINT if we have it
            bedrock_endpoint = os.environ.get("AWS_BEDROCK_ENDPOINT") or os.environ.get(
                "AWS_ENDPOINT_URL_BEDROCK_RUNTIME"
            )
            if bedrock_endpoint:
                container_args.insert(image_index, f"AWS_BEDROCK_ENDPOINT={bedrock_endpoint}")
                container_args.insert(image_index, "-e")

    # Build the shell command
    shell_cmd_parts = []

    if dev_mode:
        # Development mode: reinstall patchpal from mounted source
        # Show pip output in case of errors, but suppress normal installation messages
        shell_cmd_parts.append("pip install -e /patchpal-dev 2>&1 | grep -i error || true")
    elif "patchpal-sandbox" in sandbox_args.image:
        # Using pre-built image, skip pip install
        pass
    else:
        # Custom image, install patchpal from PyPI
        shell_cmd_parts.append("pip install -q patchpal")

    # Add network restriction script if enabled
    if sandbox_args.restrict_network:
        restriction_script = build_network_restriction_script(
            sandbox_args.allow_url, sandbox_args.test_restrictions
        )
        shell_cmd_parts.append(restriction_script)

        # If test mode, exit after testing
        if sandbox_args.test_restrictions:
            shell_cmd = "\n".join(shell_cmd_parts)  # Use newline for multi-line scripts
            container_args.extend(["bash", "-c", shell_cmd])
            return container_args, runtime

    # Add main patchpal command
    if sandbox_args.restrict_network:
        # Pass through all patchpal args via "$@" (identical to normal mode) so that
        # the autopilot subcommand and flags like --prompt-file / --max-iterations are
        # preserved. The model is included in "$@" when --model was given on the command
        # line. If no --model was provided, fall back to the MODEL/PATCHPAL_MODEL env var
        # (launch-agent-sandbox pattern).
        #
        # SECURITY: Drop capabilities before handing control to the agent. The
        # container runs as root (UID 0) and holds the privileges used to build the
        # iptables firewall: CAP_NET_ADMIN, plus on rootless Podman everything
        # --privileged grants (including CAP_SYS_ADMIN). Without dropping them, an
        # agent that can execute shell commands could run `iptables -F OUTPUT` to
        # dismantle the firewall, or `mount -o remount,rw` to make read-only mounts
        # (e.g., ~/.aws) writable.
        #
        # We drop those capabilities (see AGENT_DROPPED_CAPS) from the inheritable
        # and bounding sets via setpriv. For a root process this also clears them
        # from the effective and permitted sets, and removing them from the
        # bounding set means they cannot be re-raised.
        # The firewall rules remain in force, but the agent can no longer modify
        # netfilter or mounts. (setpriv ships with util-linux and is present in the
        # sandbox image; if it is somehow missing we fall back to a plain exec and
        # warn loudly.)
        if model_arg:
            # --model is already present in the pass-through args
            model_display = model_arg
            run_cmd = f'{patchpal_cmd} "$@"'
        else:
            # No --model on command line; supply it from the env var fallback
            model_display = "${MODEL:-$PATCHPAL_MODEL}"
            run_cmd = f'{patchpal_cmd} --model "${{MODEL:-$PATCHPAL_MODEL}}" "$@"'
        shell_cmd_parts.append(f"""
echo ""
echo "=== Starting PatchPal ==="
echo "Model: {model_display}"
echo ""
if command -v setpriv >/dev/null 2>&1; then
    echo "Dropping extra capabilities before starting agent (firewall and mounts now tamper-resistant)"
    exec setpriv --inh-caps {AGENT_DROPPED_CAPS} --bounding-set {AGENT_DROPPED_CAPS} \\
        {run_cmd}
else
    echo "⚠️  WARNING: setpriv not found - cannot drop capabilities."
    echo "⚠️  The agent runs as root and could tamper with the iptables firewall and mounts."
    exec {run_cmd}
fi
""")
    else:
        # Normal mode: use $@ to pass all arguments
        # Display model from command line or fall back to PATCHPAL_MODEL env var
        model_display = model_name if model_name else "${PATCHPAL_MODEL:-default}"
        shell_cmd_parts.append(f"""
echo ""
echo "=== Starting PatchPal ==="
echo "Model: {model_display}"
echo ""
exec {patchpal_cmd} "$@"
""")

    # Join all commands in a single bash script with proper line endings
    # Add set -e at the beginning to exit on any error
    shell_cmd = "set -e\n" + "\n".join(shell_cmd_parts)

    # Pass patchpal args after the "--" separator so they populate "$@" in the
    # bash script. This applies to both restricted and unrestricted modes.
    container_args.extend(["bash", "-c", shell_cmd, "--"] + patchpal_cmd_args)

    return container_args, runtime


def show_help():
    """Show help message."""
    help_text = """
patchpal-sandbox - Run PatchPal in an isolated container

USAGE:
    patchpal-sandbox [SCRIPT_OPTIONS] -- [PATCHPAL_ARGS...]

    Note: Script options must come BEFORE the '--' separator.
          PatchPal options must come AFTER the '--' separator.

DESCRIPTION:
    Runs PatchPal inside a Docker/Podman container with:
    - Network access (required for cloud LLMs like OpenAI, Anthropic)
    - No resource limits by default (uses Docker/Podman defaults)
    - Current directory mounted as /workspace
    - Pre-built image with patchpal installed (fast startup)
    - Auto-mounts ~/.patchpal for custom tools, config, and memory
    - Custom tools work automatically (from ~/.patchpal/tools/ and <repo>/.patchpal/tools/)

    Recommended for autopilot mode and high-risk operations.

SCRIPT OPTIONS:
    --image IMAGE       Container image to use (default: ghcr.io/amaiya/patchpal-sandbox:latest)
                        Use python:3.11-slim to get latest patchpal from PyPI (slower startup)
    --no-network        Disable network access (incompatible with cloud LLMs)
    --host-network      Use host network (for local Ollama/vLLM servers on localhost)
    --network MODE      Container network mode passed to Docker/Podman (default: bridge),
                        e.g. slirp4netns:allow_host_loopback=true (rootless Podman before 6;
                        Podman 6 uses pasta, e.g. pasta:--map-host-loopback,ADDR, untested)
    --memory LIMIT      Memory limit (e.g., 2g, 4g) - optional, no limit by default
    --cpus NUM          CPU limit (e.g., 2, 4) - optional, no limit by default
    --env-file FILE     Load environment variables from .env file (single file)
    -v, --volume HOST:CONTAINER[:ro]
                        Mount an additional volume (can be specified multiple times)
                        Example: -v /path/to/data:/data:ro
    -e, --env KEY=VALUE Pass an additional environment variable into the container
                        (can be specified multiple times)
                        Example: -e MY_VAR=value
    --restrict-network  Enable iptables firewall for network isolation
                        Automatically detects LLM endpoints from environment variables:
                        * OpenAI (OPENAI_API_KEY)
                        * Anthropic (ANTHROPIC_API_KEY)
                        * AWS Bedrock (AWS_REGION + AWS_ACCESS_KEY_ID)
                        * Azure OpenAI (AZURE_OPENAI_KEY + AZURE_OPENAI_RESOURCE)
                        * Google AI (GEMINI_API_KEY or GOOGLE_API_KEY)
                        * Groq, Cohere, Together, Replicate, etc.
                        Custom endpoints also detected from *_BASE_URL env vars
    --allow-url URL     Allow network access to specific URL (can be specified multiple times)
                        Used with --restrict-network to add additional URLs beyond auto-detected
                        Example:
                          --allow-url https://pypi.org (for pip install)
                          --allow-url https://github.com (for git operations)
    --test-restrictions Test network restrictions and exit (requires --restrict-network)
    --shell             Drop into bash shell instead of running patchpal (for debugging)
                        If --model is provided after --, sets PATCHPAL_MODEL env var automatically
    -h, --help          Show this help message

ENVIRONMENT VARIABLES:
    Environment variable behavior depends on whether --env-file is provided:

    WITHOUT --env-file (uses host environment):
      - All PATCHPAL_* variables (e.g., PATCHPAL_REQUIRE_PERMISSION)
      - All OPENAI_* variables (e.g., OPENAI_API_KEY, OPENAI_BASE_URL)
      - All ANTHROPIC_* variables (e.g., ANTHROPIC_API_KEY)
      - All AWS_* variables (e.g., AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY)
      - All AZURE_* variables (e.g., AZURE_OPENAI_KEY, AZURE_OPENAI_ENDPOINT)
      - All GOOGLE_* variables (e.g., GOOGLE_API_KEY)
      - All GROQ_* variables (e.g., GROQ_API_KEY)
      - All COHERE_* variables (e.g., COHERE_API_KEY)
      - All HUGGINGFACE_* variables (e.g., HUGGINGFACE_API_KEY)
      - All REPLICATE_* variables (e.g., REPLICATE_API_TOKEN)
      - All TOGETHER_* variables (e.g., TOGETHER_API_KEY)
      - All HOSTED_VLLM_* variables (e.g., HOSTED_VLLM_API_BASE)
      - All OLLAMA_* variables (e.g., OLLAMA_API_BASE)
      - SSL_CERT_FILE and REQUESTS_CA_BUNDLE (auto-mounted if paths exist)

    WITH --env-file (isolated mode):
      - Provider variables (API keys, endpoints) come ONLY from the .env file
      - Host provider variables are NOT passed (better isolation)
      - Host PATCHPAL_* variables are still passed (.env file values take precedence)
      - SSL certificates still auto-mounted (for HTTPS to LLM APIs)

    Example .env file:
        # API Keys
        OPENAI_API_KEY=sk-your-key-here
        ANTHROPIC_API_KEY=sk-ant-your-key-here

        # Custom endpoints (optional)
        OPENAI_BASE_URL=https://your-proxy.com/v1

        # Optional: Disable permissions for interactive mode
        # (Not needed for autopilot - it disables permissions automatically)
        # PATCHPAL_REQUIRE_PERMISSION=false

    Note: SSL_CERT_FILE and REQUESTS_CA_BUNDLE paths are auto-mounted if they exist.

CONTAINER RUNTIME:
    Auto-detects Docker or Podman. Podman preferred (rootless).
    - Linux/WSL: Runs containers directly
    - macOS/Windows: Auto-starts Podman machine if needed

SECURITY:
    - Network enabled by default (needed for cloud LLMs and web tools)
    - No resource limits by default (trust Docker/Podman and OS limits)
    - Clean environment on each run (--rm flag)
    - Workspace files visible but container has limited privileges
    - Permissions behavior:
      * Interactive mode (default): Permissions ENABLED (prompts before operations)
      * Autopilot mode: Permissions DISABLED automatically (autonomous operation)

    NETWORK RESTRICTIONS (--restrict-network):
      When enabled, uses iptables firewall to enforce network isolation:

      AUTO-DETECTION:
      * Automatically detects LLM provider APIs from environment variables
      * Detects standard providers: OpenAI, Anthropic, Google, Groq, Cohere, etc.
      * Detects custom endpoints from *_BASE_URL environment variables
      * Detects AWS Bedrock from AWS_REGION (standard or GovCloud)
      * Detects Azure OpenAI from AZURE_OPENAI_RESOURCE
      * Detects local servers from OLLAMA_API_BASE and HOSTED_VLLM_API_BASE
      * No need to manually specify --allow-url for detected providers

      FIREWALL RULES:
      - Only allowed URLs are accessible (auto-detected + --allow-url), each on its
        own port (443 for https, 80 for http, or the port in the URL, e.g. :11434)
      - DNS resolution permitted (A/AAAA records only for hostname lookup)
      - DNS exfiltration prevention: TXT, NULL, SRV records BLOCKED
      - Large DNS queries (>150 bytes) BLOCKED (prevents subdomain encoding)
      - Localhost accessible (127.0.0.1/8)
      - All other network traffic BLOCKED and LOGGED
      - Web tools and MCP automatically disabled
      - Ideal for sensitive/regulated environments

      DNS SECURITY:
      * Blocks DNS tunneling attacks that exfiltrate data via:
        - TXT records (up to 255 bytes per query)
        - NULL records (arbitrary binary data)
        - SRV records (service discovery abuse)
        - Long subdomains (base64-encoded data in domain names)
      * Only allows A and AAAA records (standard hostname resolution)
      * Logs all blocked DNS queries for security auditing

      Use cases:
      * Compliance: Meet data governance requirements
      * Security: Prevent data exfiltration
      * Testing: Verify network isolation works correctly

      Example auto-detected endpoints:
      * OPENAI_API_KEY → https://api.openai.com
      * ANTHROPIC_API_KEY → https://api.anthropic.com
      * AWS_REGION=us-gov-west-1 → https://bedrock-runtime-fips.us-gov-west-1.amazonaws.com
      * AZURE_OPENAI_RESOURCE=myresource → https://myresource.openai.azure.com

      Example additional URLs (use --allow-url):
      * Package repos: https://pypi.org, https://files.pythonhosted.org
      * Code repos: https://github.com, https://api.github.com

      Blocked connections are logged via iptables for audit purposes.

NOTES:
    - Default image (ghcr.io/amaiya/patchpal-sandbox:latest) has patchpal pre-installed for fast startup
    - First run downloads the image (~150MB, one-time)
    - Subsequent runs start instantly (no pip install needed)
    - For latest patchpal from PyPI use: --image python:3.11-slim (slower, ~10-30s pip install)
    - Current directory mounted at /workspace (read-write)
    - ~/.patchpal mounted at /root/.patchpal if it exists
    - SSL certificates auto-mounted from /etc/ssl/certs if present
    - Files in /workspace persist on host, other files are lost on exit
    - Container ~ = /root (not your host home directory)
    - Use --no-network for maximum isolation with local models only
    - For Ollama on Windows with WSL or Podman: Enable mirrored networking in .wslconfig
      (Add networkingMode=mirrored under [wsl2] to use localhost with --host-network)
    - For local Ollama setups by platform, see the "Local Models (Ollama)" section:
      https://amaiya.github.io/patchpal/usage/sandbox/#local-models-ollama

CORPORATE NETWORKS (Linux/WSL):
    If you get SSL certificate errors behind a corporate proxy/firewall:

    1. Ensure your custom CA cert is in /etc/ssl/certs/ca-certificates.crt
       (The script auto-mounts this if it exists on Linux/WSL)

    2. Or set environment variables pointing to your cert:
       export SSL_CERT_FILE=/path/to/your/ca-bundle.crt
       patchpal-sandbox -- --model openai/gpt-5.2-codex

    On macOS/Windows: Docker Desktop handles certificates differently.
    You may need to add certificates to Docker Desktop's trusted CAs.

EXAMPLES:

    # Interactive mode - permissions ENABLED (prompts before operations)
    patchpal-sandbox -- --model anthropic/claude-sonnet-5-5

    # Interactive mode - load API keys from .env file
    patchpal-sandbox --env-file .env -- --model openai/gpt-5.2-codex
    patchpal-sandbox --env-file ~/.config/patchpal/.env -- --model anthropic/claude-sonnet-5-5

    # AutoPilot mode - permissions automatically DISABLED
    patchpal-sandbox  -- autopilot --model openai/gpt-5-mini --prompt "Add error handling to auth.py"

    # AutoPilot mode - read file containing prompt and and .env file
    patchpal-sandbox --env-file .env -- autopilot --model openai/gpt-5.2-codex --prompt-file task.md

    # Network Restrictions: Auto-detect LLM API from environment
    # (Automatically allows OpenAI API if OPENAI_API_KEY is set)
    patchpal-sandbox --restrict-network --env-file .env \
      -- --model openai/gpt-5.2-codex

    # Network Restrictions: Auto-detect + additional URLs
    # (Automatically allows Anthropic API + adds PyPI for pip install)
    patchpal-sandbox --restrict-network \
      --allow-url https://pypi.org \
      --allow-url https://files.pythonhosted.org \
      --env-file .env \
      -- --model anthropic/claude-sonnet-5-5

    # Network Restrictions: Manual URLs only (no auto-detection needed)
    patchpal-sandbox --restrict-network \
      --allow-url https://api.openai.com \
      --allow-url https://api.anthropic.com \
      -- autopilot --model openai/gpt-5.2-codex --prompt "Fix the bug"

    # Network Restrictions: AWS Bedrock (auto-detected from AWS_REGION)
    patchpal-sandbox --restrict-network --env-file .env.govcloud \
      -- --model bedrock/us.anthropic.claude-3-5-sonnet-20241022-v2:0

    # Test network restrictions (verify auto-detection and firewall)
    patchpal-sandbox --restrict-network --env-file .env --test-restrictions

    # Network Restrictions: Ollama on Windows, patchpal-sandbox in WSL with rootless Podman
    # (auto-detected from OLLAMA_API_BASE). Ollama stays on localhost: allow_host_loopback
    # lets the container reach WSL's localhost at 10.0.2.2, which WSL mirrored networking
    # shares with Windows. Only use allow_host_loopback with --restrict-network, which
    # limits the container to Ollama's port.
    # Tested with Podman 3.4.4 and WSL mirrored networking. Needs slirp4netns installed on
    # Podman 5; slirp4netns is removed in Podman 6, which uses pasta instead. pasta's
    # --map-host-loopback option is the likely equivalent (untested). Check: podman --version
    export OLLAMA_API_BASE=http://10.0.2.2:11434
    patchpal-sandbox --network slirp4netns:allow_host_loopback=true --restrict-network -- --model ollama_chat/gemma4:e4b

    # Network Restrictions: other setups need Ollama reachable over the network.
    # Can't be combined with --host-network. Ollama must listen on an address the
    # container can reach, e.g. all interfaces (OLLAMA_HOST=0.0.0.0). WARNING: Ollama
    # has no authentication, so this lets anyone who can reach your machine use it;
    # restrict port 11434 with a firewall. Untested.
    # Podman: http://host.containers.internal:11434
    # Docker Desktop: http://host.docker.internal:11434
    export OLLAMA_API_BASE=http://host.containers.internal:11434
    patchpal-sandbox --restrict-network -- --model ollama_chat/gemma4:e4b

    # Ollama on the same computer, without network restrictions: use host network to
    # reach Ollama on localhost (don't set OLLAMA_API_BASE). Tested with Ollama on
    # Windows, both with patchpal-sandbox in WSL and with Podman on Windows, using WSL
    # mirrored networking (networkingMode=mirrored under [wsl2] in .wslconfig).
    # Expected to work on Linux; not on macOS, where containers run in a VM.
    patchpal-sandbox --host-network -- --model ollama_chat/qwen3:8b # interactive
    patchpal-sandbox --host-network -- autopilot --model ollama_chat/qwen3:8b # autopilot

    # Ollama with Docker Desktop (Windows/macOS): bridge networking, no --host-network.
    # host.docker.internal is a Docker Desktop feature, not available by default with
    # Docker on Linux. Untested.
    export OLLAMA_API_BASE=http://host.docker.internal:11434
    patchpal-sandbox -- --model ollama_chat/qwen3:8b

    # Windows Command Prompt sets variables with `set` instead of `export`:
    #   set OLLAMA_API_BASE=http://host.docker.internal:11434
    # PowerShell: $env:OLLAMA_API_BASE = "http://host.docker.internal:11434"

    # Debugging: Drop into shell inside container
    patchpal-sandbox --env-file .env --shell

    # Debugging: Drop into shell with model pre-configured
    patchpal-sandbox --env-file .env --shell -- --model anthropic/claude-sonnet-5-5
    # Inside container: just run 'patchpal' (uses PATCHPAL_MODEL automatically)


SEE ALSO:
    - docs/usage/autopilot.md - Autopilot safety guidelines
    - docs/safety.md - General safety and security considerations
"""
    print(help_text)


def main():
    """Entry point for patchpal-sandbox command."""

    # Check for help first (before parsing anything)
    if "-h" in sys.argv or "--help" in sys.argv:
        show_help()
        sys.exit(0)

    # Parse arguments (everything before -- is for sandbox, everything after is for patchpal)
    try:
        separator_idx = sys.argv.index("--")
        sandbox_argv = sys.argv[1:separator_idx]
        patchpal_argv = sys.argv[separator_idx + 1 :]
    except ValueError:
        # No separator found - all args are for sandbox
        sandbox_argv = sys.argv[1:]
        patchpal_argv = []

    # If no arguments at all, check if PATCHPAL_MODEL is set
    # If model is set via env var, allow running with no args
    # Otherwise show help
    if not sandbox_argv and not patchpal_argv:
        if not os.environ.get("PATCHPAL_MODEL"):
            show_help()
            sys.exit(0)
        # PATCHPAL_MODEL is set - proceed with defaults

    # Parse sandbox arguments
    parser = argparse.ArgumentParser(add_help=False)  # We handle help manually
    parser.add_argument("--image", default="ghcr.io/amaiya/patchpal-sandbox:latest")
    parser.add_argument("--network", default="bridge")
    parser.add_argument("--no-network", action="store_true")
    parser.add_argument("--host-network", action="store_true")
    parser.add_argument("--memory", default=None)
    parser.add_argument("--cpus", type=float, default=None)
    parser.add_argument("--env-file", default=None)
    parser.add_argument(
        "--dev",
        action="store_true",
        help="Mount local patchpal code for development (requires being run from patchpal repo root)",
    )
    # Network restriction options
    parser.add_argument(
        "--restrict-network",
        action="store_true",
        help="Enable iptables firewall to restrict network access (use with --allow-url)",
    )
    parser.add_argument(
        "--allow-url",
        action="append",
        default=[],
        help="Allow network access to specific URL (can be specified multiple times, requires --restrict-network)",
    )
    parser.add_argument(
        "--test-restrictions",
        action="store_true",
        help="Test network restrictions and exit (requires --restrict-network)",
    )
    parser.add_argument(
        "--shell",
        action="store_true",
        help="Drop into bash shell instead of running patchpal (for debugging)",
    )
    parser.add_argument(
        "-v",
        "--volume",
        action="append",
        default=[],
        metavar="HOST:CONTAINER[:ro]",
        help="Mount an additional volume into the container (can be specified multiple times). "
        "Example: -v /path/to/data:/data:ro",
    )
    parser.add_argument(
        "-e",
        "--env",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Pass an additional environment variable into the container "
        "(can be specified multiple times). Example: -e MY_VAR=value",
    )

    try:
        sandbox_args = parser.parse_args(sandbox_argv)
    except SystemExit:
        show_help()
        sys.exit(1)

    # Validate network restriction arguments
    if sandbox_args.test_restrictions and not sandbox_args.restrict_network:
        print("❌ Error: --test-restrictions requires --restrict-network", file=sys.stderr)
        sys.exit(1)

    if sandbox_args.allow_url and not sandbox_args.restrict_network:
        print("⚠️  Warning: --allow-url has no effect without --restrict-network", file=sys.stderr)

    # With --host-network the container shares the host's network stack, so the
    # firewall rules from --restrict-network would apply to the host itself
    if sandbox_args.restrict_network and sandbox_args.host_network:
        print(
            "❌ Error: --restrict-network can't be combined with --host-network "
            "(the firewall would apply to the host's network).",
            file=sys.stderr,
        )
        print(
            "    For Ollama on Windows with patchpal-sandbox in WSL (rootless Podman, WSL\n"
            "    mirrored networking), let the container reach localhost instead (Ollama\n"
            "    stays on localhost):\n"
            "\n"
            "    export OLLAMA_API_BASE=http://10.0.2.2:11434\n"
            "    patchpal-sandbox --network slirp4netns:allow_host_loopback=true "
            "--restrict-network -- --model ollama_chat/gemma4:e4b\n"
            "\n"
            "    (Tested with Podman 3.4.4. Needs slirp4netns installed on Podman 5;\n"
            "    slirp4netns is removed in Podman 6, which uses pasta instead. pasta's\n"
            "    --map-host-loopback option is the likely equivalent, but is untested.)\n"
            "\n"
            "    For other setups, Ollama must be reachable over the network, e.g. with\n"
            "    OLLAMA_HOST=0.0.0.0. WARNING: Ollama has no authentication, so this lets\n"
            "    anyone who can reach your machine use it. Restrict port 11434 with a\n"
            "    firewall, or use --host-network without --restrict-network instead.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Handle network flags
    if sandbox_args.no_network:
        sandbox_args.network = "none"
    elif sandbox_args.host_network:
        sandbox_args.network = "host"

    # Load .env file if specified
    env_file_keys = set()
    if sandbox_args.env_file:
        print(f"Loading environment variables from: {sandbox_args.env_file}")
        env_file_keys = load_env_file(sandbox_args.env_file)

    # If LITELLM_KWARGS contains AWS params, normalize env var names to uppercase
    # This must happen before endpoint detection for AWS Bedrock auto-detection to work
    litellm_kwargs = os.environ.get("PATCHPAL_LITELLM_KWARGS") or os.environ.get(
        "LITELLM_KWARGS", ""
    )
    if litellm_kwargs and "aws_" in litellm_kwargs.lower():
        # Try to parse as JSON first
        try:
            import json

            kwargs_dict = json.loads(litellm_kwargs)
            # Extract AWS parameters and set as environment variables
            for key, value in kwargs_dict.items():
                if key.lower().startswith("aws_"):
                    upper_key = key.upper()
                    if upper_key not in os.environ:
                        os.environ[upper_key] = value
                    env_file_keys.add(upper_key)
        except (json.JSONDecodeError, ValueError):
            # Not JSON, check if individual env vars exist (comma-separated format)
            for key, value in list(os.environ.items()):
                if key.lower().startswith("aws_"):
                    upper_key = key.upper()
                    if upper_key not in os.environ:
                        os.environ[upper_key] = value
                    env_file_keys.add(upper_key)

    # Auto-detect LLM endpoints if network restrictions are enabled
    detected_endpoints = []
    if sandbox_args.restrict_network:
        detected_endpoints = detect_llm_endpoints_from_env()
        if detected_endpoints:
            print("\n🔍 Auto-detected LLM endpoints from environment:")
            for url in detected_endpoints:
                print(f"   - {url}")
            print()

        # Combine user-specified and auto-detected URLs
        all_allowed_urls = list(sandbox_args.allow_url) + detected_endpoints
        # Deduplicate
        all_allowed_urls = list(dict.fromkeys(all_allowed_urls))  # Preserves order
        sandbox_args.allow_url = all_allowed_urls

        # Update warning if still no URLs
        if not sandbox_args.allow_url:
            print(
                "⚠️  Warning: --restrict-network enabled but no LLM endpoints detected",
                file=sys.stderr,
            )
            print("    Set API keys (e.g., OPENAI_API_KEY) or use --allow-url", file=sys.stderr)
            print(
                "    All external network access will be blocked (DNS and localhost only)",
                file=sys.stderr,
            )

    # Build container command
    container_args, runtime = build_container_args(sandbox_args, patchpal_argv, env_file_keys)

    # Show what we're doing
    print(f"Using container runtime: {runtime}")
    print(f"Image: {sandbox_args.image}")
    print(f"Network: {sandbox_args.network}")
    print(f"Workspace: {os.getcwd()}")

    # Show network restriction settings
    if sandbox_args.restrict_network:
        print("\n🔒 Network Restrictions: ENABLED")
        if sandbox_args.allow_url:
            # Separate auto-detected from manually specified
            auto_detected_set = set(detected_endpoints)

            print("   Allowed URLs:")
            for url in sandbox_args.allow_url:
                if url in auto_detected_set:
                    print(f"     - {url} (auto-detected)")
                else:
                    print(f"     - {url}")
        else:
            print("   Allowed URLs: NONE (only DNS and localhost)")

        if sandbox_args.test_restrictions:
            print("   Mode: TEST (will validate restrictions and exit)")
        else:
            print("   Mode: ENFORCED (iptables firewall active)")
        print("   Web tools: DISABLED")
        print("   MCP tools: DISABLED")

    # Debug: Show SSL cert files being mounted (if any)
    ssl_env_vars = {
        k: v for k, v in os.environ.items() if "SSL" in k or "CERT" in k or "CA_BUNDLE" in k
    }
    if ssl_env_vars and sandbox_args.dev:
        print("\n🔒 SSL environment variables (dev mode debug):")
        for k, v in ssl_env_vars.items():
            print(f"  {k}={v}")

    print()

    # Run container
    try:
        result = subprocess.run(container_args, check=False)
        sys.exit(result.returncode)
    except KeyboardInterrupt:
        print("\n\n⚠️  Interrupted by user (Ctrl-C)", file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        print(f"❌ Error running container: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
