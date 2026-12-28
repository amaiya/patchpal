"""Tests for patchpal-sandbox network restrictions (allowed URLs, ports, flag validation)."""

import re
import shutil
import subprocess
import sys
from unittest import mock

import pytest

from patchpal.cli import sandbox


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://api.openai.com", ("api.openai.com", 443)),
        ("https://api.openai.com/v1", ("api.openai.com", 443)),
        ("http://example.com", ("example.com", 80)),
        ("http://host.containers.internal:11434", ("host.containers.internal", 11434)),
        ("http://localhost:8000/v1", ("localhost", 8000)),
        ("api.groq.com", ("api.groq.com", 443)),  # No scheme: treated as https
        ("http://host:99999", (None, None)),  # Invalid port
        ("https://", (None, None)),  # No hostname
    ],
)
def test_parse_allowed_url(url, expected):
    assert sandbox.parse_allowed_url(url) == expected


def _firewall_lines(script):
    """Return the iptables ACCEPT lines for allowed IPs, with the port loop expanded."""
    return re.findall(r"iptables -A OUTPUT -d \$IP -p tcp --dport \$PORT -j ACCEPT", script)


def test_script_pairs_each_host_with_its_port():
    script = sandbox.build_network_restriction_script(
        ["https://api.openai.com", "http://host.containers.internal:11434"]
    )
    # The firewall rule uses the per-entry port, not a hardcoded 443
    assert _firewall_lines(script)
    assert "--dport 443 -j ACCEPT" not in script
    # Each hostname is resolved without its scheme or port
    assert 'HOSTNAME="api.openai.com"' in script
    assert 'HOSTNAME="host.containers.internal"' in script
    # Resolved IPs are recorded with their port
    assert '$IP 443"' in script
    assert '$IP 11434"' in script


def test_script_skips_unsafe_hostnames(capsys):
    """Hostnames go into a shell script, so anything with shell metacharacters is skipped."""
    script = sandbox.build_network_restriction_script(['https://evil.com";rm -rf ~;"'])
    assert "evil.com" not in script
    assert "rm -rf" not in script
    assert "Skipping invalid allowed URL" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "win32", reason="requires bash")
def test_script_allowed_ip_loop_produces_ip_port_pairs():
    """Run the resolution and allow loops in bash with stubbed getent/iptables."""
    script = sandbox.build_network_restriction_script(
        ["https://api.openai.com", "http://host.containers.internal:11434"],
        block_dns_exfil=False,
    )
    # Keep only the part between URL resolution and the final DROP rules
    start = script.index('ALLOWED_IPS=""')
    end = script.index("# Allow established connections")
    body = script[start:end]
    # Drop the resolver and localhost sections, which need /etc/resolv.conf
    body = re.sub(r"# Install iptables.*?(?=# Allow each resolved IP)", "", body, flags=re.S)

    stub = """
getent() {
    case "$1:$2" in
        ahostsv4:api.openai.com) echo "1.1.1.1 STREAM api.openai.com"; echo "1.1.1.2 STREAM api.openai.com" ;;
        ahostsv4:host.containers.internal) echo "10.0.2.2 STREAM host.containers.internal" ;;
    esac
}
iptables() { echo "RULE $*"; }
"""
    result = subprocess.run(["bash", "-c", stub + body], capture_output=True, text=True, check=True)
    rules = [line for line in result.stdout.splitlines() if line.startswith("RULE")]
    assert rules == [
        "RULE -A OUTPUT -d 1.1.1.1 -p tcp --dport 443 -j ACCEPT",
        "RULE -A OUTPUT -d 1.1.1.2 -p tcp --dport 443 -j ACCEPT",
        "RULE -A OUTPUT -d 10.0.2.2 -p tcp --dport 11434 -j ACCEPT",
    ]


def _run_firewall_section(script, stub):
    """Run everything from URL resolution to the rule listing, with stubbed commands."""
    start = script.index('ALLOWED_IPS=""')
    end = script.index('echo "=== Firewall rules active ==="')
    result = subprocess.run(
        ["bash", "-c", stub + script[start:end]], capture_output=True, text=True
    )
    return result


# api.anthropic.com resolved to IPv6 only with `getent hosts` on GitHub's runners, and the
# old script handed that address to iptables, which failed.
DUAL_STACK_GETENT = """
getent() {
    case "$1:$2" in
        ahostsv4:api.anthropic.com) echo "160.79.104.10 STREAM api.anthropic.com" ;;
        ahostsv6:api.anthropic.com)
            echo "2607:6bc0::10 STREAM api.anthropic.com"
            echo "2607:6bc0::10 DGRAM"
            echo "::ffff:160.79.104.10 RAW" ;;
    esac
}
iptables() { echo "RULE4 $*"; }
"""


@pytest.mark.skipif(sys.platform == "win32", reason="requires bash")
def test_script_restricts_ipv6_with_ip6tables():
    script = sandbox.build_network_restriction_script(["https://api.anthropic.com"])
    stub = DUAL_STACK_GETENT + 'ip6tables() { echo "RULE6 $*"; }\n'
    result = _run_firewall_section(script, stub)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    v4 = [line for line in lines if line.startswith("RULE4")]
    v6 = [line for line in lines if line.startswith("RULE6")]
    # IPv6 addresses never go to iptables (that broke on GitHub), IPv4 ones never to ip6tables
    assert not any(":" in line.split(" -d ")[-1].split()[0] for line in v4 if " -d " in line)
    assert "RULE4 -A OUTPUT -d 160.79.104.10 -p tcp --dport 443 -j ACCEPT" in v4
    assert v4[-1] == "RULE4 -A OUTPUT -j DROP"
    # IPv6: same allow-then-drop policy; the IPv4-mapped address is left out
    assert "RULE6 -A OUTPUT -d 2607:6bc0::10 -p tcp --dport 443 -j ACCEPT" in v6
    assert not any("::ffff:" in line for line in v6)
    assert v6[-1] == "RULE6 -A OUTPUT -j DROP"
    assert "RULE6 -A OUTPUT -o lo -j ACCEPT" in v6


@pytest.mark.skipif(sys.platform == "win32", reason="requires bash")
def test_script_refuses_ipv6_it_cannot_restrict(tmp_path):
    """If the container has IPv6 but ip6tables doesn't work, fail instead of leaving it open."""
    script = sandbox.build_network_restriction_script(["https://api.anthropic.com"])
    script = script.replace("/proc/net/if_inet6", str(tmp_path / "if_inet6"))
    (tmp_path / "if_inet6").write_text(
        "fe800000000000000000000000000001 02 40 20 80     eth0\n"
        "00000000000000000000000000000001 01 80 10 80       lo\n"
    )
    stub = DUAL_STACK_GETENT + "ip6tables() { return 3; }\n"
    result = _run_firewall_section(script, stub)
    assert result.returncode == 1
    assert "IPv6, but ip6tables isn't usable" in result.stdout


def test_ollama_and_vllm_endpoints_are_detected(monkeypatch):
    for key in list(sandbox.os.environ):
        if key.endswith(
            ("_API_KEY", "_API_BASE", "_BASE_URL", "_ENDPOINT", "_API_TOKEN")
        ) or key.startswith("AWS_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OLLAMA_API_BASE", "http://host.containers.internal:11434")
    monkeypatch.setenv("HOSTED_VLLM_API_BASE", "http://10.0.0.5:8000")
    detected = sandbox.detect_llm_endpoints_from_env()
    assert "http://host.containers.internal:11434" in detected
    assert "http://10.0.0.5:8000" in detected


def test_restrict_network_with_host_network_is_rejected(monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        ["patchpal-sandbox", "--restrict-network", "--host-network", "--", "--model", "x"],
    )
    with mock.patch.object(sandbox, "build_container_args") as build:
        with pytest.raises(SystemExit) as exc:
            sandbox.main()
    assert exc.value.code == 1
    build.assert_not_called()
    assert "can't be combined with --host-network" in capsys.readouterr().err


class _SandboxArgs:
    """Minimal stand-in for parsed sandbox args (unset options default to None)."""

    network = "bridge"
    env_file = None
    dev = False
    image = "ghcr.io/amaiya/patchpal-sandbox:latest"
    env = []
    volume = []

    def __getattr__(self, name):
        return None


@pytest.mark.parametrize(
    "var, value",
    [
        ("OLLAMA_API_BASE", "http://host.containers.internal:11434"),
        ("HOSTED_VLLM_API_BASE", "http://10.0.0.5:8000"),
    ],
)
def test_local_server_endpoints_reach_the_container(monkeypatch, var, value):
    """An endpoint the firewall allows is useless unless PatchPal in the container sees it."""
    monkeypatch.setenv(var, value)
    with (
        mock.patch.object(sandbox, "detect_runtime", return_value="podman"),
        mock.patch.object(sandbox, "ensure_podman_machine"),
    ):
        args, _ = sandbox.build_container_args(_SandboxArgs(), ["--model", "x"])
    assert f"{var}={value}" in args


def _audit_user_args(monkeypatch, env=()):
    monkeypatch.delenv("PATCHPAL_AUDIT_USER", raising=False)
    sandbox_args = _SandboxArgs()
    sandbox_args.env = list(env)
    with (
        mock.patch.object(sandbox, "detect_runtime", return_value="podman"),
        mock.patch.object(sandbox, "ensure_podman_machine"),
        mock.patch.object(sandbox.getpass, "getuser", return_value="alice"),
    ):
        args, _ = sandbox.build_container_args(sandbox_args, ["--model", "x"])
    return [a for a in args if a.startswith("PATCHPAL_AUDIT_USER=")]


def test_host_user_is_passed_for_the_audit_log(monkeypatch):
    """The container runs as root with no USER, so the audit log needs the host user."""
    assert _audit_user_args(monkeypatch) == ["PATCHPAL_AUDIT_USER=alice"]


def test_explicit_audit_user_is_not_overridden(monkeypatch):
    assert _audit_user_args(monkeypatch, ["PATCHPAL_AUDIT_USER=bob"]) == ["PATCHPAL_AUDIT_USER=bob"]


def _headless_args(monkeypatch, env=(), host_value=None):
    if host_value is None:
        monkeypatch.delenv("PATCHPAL_BROWSER_HEADLESS", raising=False)
    else:
        monkeypatch.setenv("PATCHPAL_BROWSER_HEADLESS", host_value)
    sandbox_args = _SandboxArgs()
    sandbox_args.env = list(env)
    with (
        mock.patch.object(sandbox, "detect_runtime", return_value="podman"),
        mock.patch.object(sandbox, "ensure_podman_machine"),
    ):
        args, _ = sandbox.build_container_args(sandbox_args, ["--model", "x"])
    return [a for a in args if a.startswith("PATCHPAL_BROWSER_HEADLESS=")]


def test_browser_is_headless_in_the_container(monkeypatch):
    """Containers have no display, so the browser tools need headless Chromium."""
    assert _headless_args(monkeypatch) == ["PATCHPAL_BROWSER_HEADLESS=true"]


def test_explicit_headless_setting_is_not_overridden(monkeypatch):
    assert _headless_args(monkeypatch, ["PATCHPAL_BROWSER_HEADLESS=false"]) == [
        "PATCHPAL_BROWSER_HEADLESS=false"
    ]
    assert _headless_args(monkeypatch, host_value="false") == ["PATCHPAL_BROWSER_HEADLESS=false"]


def _restricted_script(monkeypatch):
    """Return the bash script patchpal-sandbox runs with --restrict-network."""
    sandbox_args = _SandboxArgs()
    sandbox_args.restrict_network = True
    sandbox_args.allow_url = ["https://example.com"]
    with (
        mock.patch.object(sandbox, "detect_runtime", return_value="docker"),
        mock.patch.object(sandbox, "ensure_podman_machine"),
    ):
        args, _ = sandbox.build_container_args(sandbox_args, ["--model", "x"])
    return args[args.index("-c") + 1]


def test_agent_drops_firewall_and_mount_capabilities(monkeypatch):
    """The agent must not keep NET_ADMIN (iptables) or SYS_ADMIN (mount/umount)."""
    script = _restricted_script(monkeypatch)
    line = next(line for line in script.splitlines() if "exec setpriv" in line)
    assert f"--inh-caps {sandbox.AGENT_DROPPED_CAPS}" in line
    assert f"--bounding-set {sandbox.AGENT_DROPPED_CAPS}" in line
    dropped = sandbox.AGENT_DROPPED_CAPS.split(",")
    for cap in ("-net_admin", "-net_raw", "-sys_admin"):
        assert cap in dropped
    # Only drops: "-all,+..." would fail where a kept capability isn't granted
    assert all(cap.startswith("-") for cap in dropped)
    assert "-all" not in dropped


def _image_available():
    if not shutil.which("podman"):
        return False
    result = subprocess.run(
        ["podman", "image", "exists", "ghcr.io/amaiya/patchpal-sandbox:latest"],
        capture_output=True,
    )
    return result.returncode == 0


@pytest.mark.container
@pytest.mark.skipif(not _image_available(), reason="requires podman and the sandbox image")
@pytest.mark.parametrize("mode", ["--cap-add=NET_ADMIN", "--privileged"])
def test_dropped_capabilities_in_container(mode, tmp_path):
    """The agent starts, but can't remount read-only mounts or change the firewall."""
    probe = (
        "mount -o remount,rw,bind /ro 2>/dev/null && echo remount-allowed; "
        "iptables -F OUTPUT 2>/dev/null && echo iptables-allowed; "
        "echo started"
    )
    result = subprocess.run(
        [
            "podman",
            "run",
            "--rm",
            mode,
            "--cgroup-manager=cgroupfs",
            "-v",
            f"{tmp_path}:/ro:ro",
            "ghcr.io/amaiya/patchpal-sandbox:latest",
            "setpriv",
            "--inh-caps",
            sandbox.AGENT_DROPPED_CAPS,
            "--bounding-set",
            sandbox.AGENT_DROPPED_CAPS,
            "sh",
            "-c",
            probe,
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "started" in result.stdout, result.stderr
    assert "remount-allowed" not in result.stdout
    assert "iptables-allowed" not in result.stdout


def _patchpal_mounts(monkeypatch, tmp_path):
    """Return the -v mounts patchpal-sandbox makes for ~/.patchpal."""
    home = tmp_path / "home"
    (home / ".patchpal").mkdir(parents=True)
    work = tmp_path / "myrepo"
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # expanduser on Windows
    monkeypatch.chdir(work)
    with (
        mock.patch.object(sandbox, "detect_runtime", return_value="docker"),
        mock.patch.object(sandbox, "ensure_podman_machine"),
    ):
        args, _ = sandbox.build_container_args(_SandboxArgs(), ["--model", "x"])
    mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
    return home, [m for m in mounts if ".patchpal" in m]


def test_patchpal_dir_is_mounted_read_only_except_this_repo(monkeypatch, tmp_path):
    """The agent must not be able to plant tools, skills, or MCP config for host sessions.

    Only this repository's folder is writable, and it's the same host folder
    PatchPal uses outside the sandbox (~/.patchpal/repos/<repo name>), so
    sandbox sessions for different repos don't share memory or audit logs.
    """
    home, mounts = _patchpal_mounts(monkeypatch, tmp_path)
    repo_dir = home / ".patchpal" / "repos" / "myrepo"
    assert mounts == [
        f"{home / '.patchpal'}:/root/.patchpal:ro",
        f"{repo_dir}:/root/.patchpal/repos/workspace",
    ]
    # Created so the writable mount applies (and MEMORY.md has somewhere to go)
    assert repo_dir.is_dir()
    # Not created by PatchPal (podman may still add an empty mount point there)
    assert not (home / ".patchpal" / "repos" / "workspace").exists()


def test_patchpal_repo_folder_falls_back_to_workspace_at_root(monkeypatch, tmp_path):
    """Started from /, the directory name is empty: never mount all of repos/ writable."""
    home = tmp_path / "home"
    (home / ".patchpal").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # expanduser on Windows
    monkeypatch.setattr(sandbox.os, "getcwd", lambda: "/")
    with (
        mock.patch.object(sandbox, "detect_runtime", return_value="docker"),
        mock.patch.object(sandbox, "ensure_podman_machine"),
    ):
        args, _ = sandbox.build_container_args(_SandboxArgs(), ["--model", "x"])
    mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v" and ".patchpal" in args[i + 1]]
    assert f"{home / '.patchpal' / 'repos' / 'workspace'}:/root/.patchpal/repos/workspace" in mounts
    assert not any(m.startswith(f"{home / '.patchpal' / 'repos'}:") for m in mounts)


# iptables stub for a kernel without xt_string/xt_length (e.g., stock WSL2): those
# rules fail the way real iptables does, everything else succeeds.
NO_STRING_MATCH_IPTABLES = """
iptables() {
    case " $* " in
        *" -m string "*|*" -m length "*) echo "RULE_APPEND failed" >&2; return 4 ;;
    esac
    echo "RULE4 $*"
}
ip6tables() { echo "RULE6 $*"; }
"""


@pytest.mark.skipif(sys.platform == "win32", reason="requires bash")
def test_script_adds_dns_exfil_rules_when_supported():
    script = sandbox.build_network_restriction_script(
        ["https://api.anthropic.com"], allow_weak_dns_filter=False
    )
    stub = DUAL_STACK_GETENT + 'ip6tables() { echo "RULE6 $*"; }\n'
    result = _run_firewall_section(script, stub)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RULE4 -A OUTPUT -p udp --dport 53 -m string" in result.stdout
    assert "RULE4 -A OUTPUT -p udp --dport 53 -m length" in result.stdout
    assert "DNS exfiltration protections active" in result.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="requires bash")
def test_script_refuses_kernel_without_string_match_by_default(monkeypatch):
    monkeypatch.delenv("PATCHPAL_SANDBOX_ALLOW_WEAK_DNS_FILTER", raising=False)
    script = sandbox.build_network_restriction_script(["https://api.anthropic.com"])
    result = _run_firewall_section(script, DUAL_STACK_GETENT + NO_STRING_MATCH_IPTABLES)
    assert result.returncode == 1
    assert "lacks the iptables 'string'/'length' matches" in result.stdout
    assert "PATCHPAL_SANDBOX_ALLOW_WEAK_DNS_FILTER=true" in result.stdout
    assert "RULE4 -A OUTPUT -j DROP" not in result.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="requires bash")
@pytest.mark.parametrize("via_env", [True, False])
def test_script_can_opt_into_weak_dns_filter(monkeypatch, via_env):
    if via_env:
        monkeypatch.setenv("PATCHPAL_SANDBOX_ALLOW_WEAK_DNS_FILTER", "true")
        script = sandbox.build_network_restriction_script(["https://api.anthropic.com"])
    else:
        monkeypatch.delenv("PATCHPAL_SANDBOX_ALLOW_WEAK_DNS_FILTER", raising=False)
        script = sandbox.build_network_restriction_script(
            ["https://api.anthropic.com"], allow_weak_dns_filter=True
        )
    result = _run_firewall_section(script, DUAL_STACK_GETENT + NO_STRING_MATCH_IPTABLES)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DNS-exfiltration rules are SKIPPED" in result.stdout
    # Everything else is still in place
    lines = [line for line in result.stdout.splitlines() if line.startswith("RULE4")]
    assert "RULE4 -A OUTPUT -d 160.79.104.10 -p tcp --dport 443 -j ACCEPT" in lines
    assert any("--dport 53 -j ACCEPT" in line for line in lines)
    assert lines[-1] == "RULE4 -A OUTPUT -j DROP"
