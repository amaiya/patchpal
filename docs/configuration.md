# Configuration

PatchPal can be configured through `PATCHPAL_*` environment variables to customize behavior, security, and performance.

### Model Selection

```bash
export PATCHPAL_MODEL=openai/gpt-5.2          # Override default model
# Priority: CLI arg > PATCHPAL_MODEL env var > default (anthropic/claude-opus-5-5)

# Extra LiteLLM parameters (JSON format)
export PATCHPAL_LITELLM_KWARGS='{"reasoning_effort": "high", "temperature": 0.7}'
# Use for: reasoning models (gpt-oss, deepseek-reasoner), temperature, max_tokens, etc.
# See: https://docs.litellm.ai/docs/completion/input

# Turn off thinking for Ollama reasoning models (e.g., LFM, Qwen3); sent to Ollama as think=false.
# Must be exactly "none" ("low"/"medium" keep it on). gpt-oss can't turn it off (use "low").
export PATCHPAL_LITELLM_KWARGS='{"reasoning_effort": "none"}'

# AWS GovCloud Bedrock example (static access keys)
export PATCHPAL_LITELLM_KWARGS='{"aws_region_name": "fill in", "aws_bedrock_runtime_endpoint": "fill in", "aws_access_key_id": "fill in", "aws_secret_access_key": "fill in"}'
```

#### AWS Bedrock with SSO / ADFS

PatchPal uses LiteLLM for all LLM connections, and LiteLLM delegates AWS authentication to
boto3's standard credential chain. This means **AWS SSO/ADFS works out of the box** — no
PatchPal-specific configuration or `aws_*` keys are required. Just set up a named profile and
point `AWS_PROFILE` at it:

```bash
# One-time: create an SSO profile (e.g., named "Bedrock")
aws configure sso

# Authenticate (SSO sessions typically last ~8 hours; re-run when it expires)
aws sso login --profile Bedrock

# Tell PatchPal/LiteLLM/boto3 which profile to use
export AWS_PROFILE=Bedrock
export AWS_REGION=us-gov-east-1   # or your Bedrock region

patchpal --model bedrock/<your-model-or-inference-profile-arn>
```

boto3 reads `AWS_PROFILE` automatically and resolves the SSO credentials (and the cached SSO
token) from `~/.aws`. Static access keys (`AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`) remain
fully supported for non-SSO environments.

!!! warning "Static access keys override `AWS_PROFILE`"
    boto3's credential chain ranks `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` environment
    variables **above** `AWS_PROFILE`. If those variables are set (sometimes injected by other
    tooling), they win — and PatchPal authenticates as that IAM user instead of your SSO role.
    A common symptom is a Bedrock error like:

    ```
    User: arn:aws-us-gov:iam::...:user/<name> is not authorized to perform:
    bedrock:InvokeModel on resource: arn:aws-us-gov:bedrock:...:inference-profile/...
    ```

    If you intend to use SSO, unset the static keys first:

    ```bash
    unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
    export AWS_PROFILE=Bedrock
    aws sso login --profile Bedrock
    ```

!!! note "Sandbox mode"
    When running in [sandbox mode](usage/sandbox.md), PatchPal automatically mounts your
    host `~/.aws` directory (read-only) into the container so the SSO profile and token are
    available inside the sandbox. With `--restrict-network`, Bedrock endpoints are also added to
    the firewall allowlist when `AWS_PROFILE` is set. Refresh the SSO token on the host with
    `aws sso login --profile <name>` when it expires.

### Security & Permissions

By default, PatchPal asks for your approval before write operations (e.g., `write_file`, `edit_file`) and before shell commands that are not auto-approved. Read-only operations and harmless shell commands run without prompting.


#### Turning Off Approval Prompts

Setting `PATCHPAL_REQUIRE_PERMISSION=false` turns off these approval prompts, and [autopilot mode](usage/autopilot.md) runs without them. In either case, run PatchPal in [sandbox mode](usage/sandbox.md) so the agent stays isolated from your host system.

```bash
# Interactive session in the sandbox with approval prompts turned off
PATCHPAL_REQUIRE_PERMISSION=false patchpal-sandbox -- --model anthropic/claude-sonnet-5-5
```

#### Maximum Security Mode

For environments requiring the highest level of security, use the `--maximum-security` CLI flag:

```bash
patchpal --maximum-security
```

This single flag enables **all** security restrictions:
- **Permission for all operations**: Requires approval for ALL operations including read operations (`read_file`, `find`, etc.)
- **Repository-only access**: Blocks reading/writing files outside the repository directory (`PATCHPAL_RESTRICT_TO_REPO=true`)
- **Web access disabled**: Disables web search and fetch tools to prevent data spillage (`PATCHPAL_ENABLE_WEB=false`)

**When to use:**
- Processing sensitive codebases with PII or confidential data
- Working in compliance-driven environments (HIPAA, SOC2, etc.)
- Evaluating untrusted prompts or skills

**Granular Control:**

You can also enable these restrictions individually:

```bash
# Require permission for all operations (including reads)
patchpal --require-permission-for-all

# Or use environment variables for fine-grained control
export PATCHPAL_RESTRICT_TO_REPO=true  # Block access outside repository
export PATCHPAL_ENABLE_WEB=false       # Disable web access
patchpal
```

In addition, the `run_shell` tool also includes [built-in guardrails](https://amaiya.github.io/patchpal/features/tools/#run_shell).

For maximum isolation, you can run PatchPal inside a sandboxed container using [`patchpal-sandbox`](https://amaiya.github.io/patchpal/usage/sandbox/):

```bash
# Interactive mode (permissions enabled by default)
patchpal-sandbox

# Or specify a model (pass arguments after --)
patchpal-sandbox -- --model <litellm_model_id>

# Autopilot mode (permissions disabled automatically)
patchpal-sandbox -- autopilot --prompt "..."
```

This provides a fully isolated environment with restricted access to your host system. Permissions remain enabled in interactive mode but are automatically disabled when using the `autopilot` subcommand.

#### Environment Variables

```bash
# Permission System
export PATCHPAL_REQUIRE_PERMISSION=true      # Prompt before executing commands/modifying files (default: true)
                                              # ⚠️  WARNING: Setting to false disables prompts - only use in trusted environments
                                              # Note: Automatically set to false by autopilot mode (patchpal-autopilot command)
                                              # When using patchpal-sandbox:
                                              #   - Interactive mode (default): permissions ENABLED
                                              #   - Autopilot mode (autopilot subcommand): permissions DISABLED automatically

# File Safety
export PATCHPAL_MAX_FILE_SIZE=512000         # Maximum file size in bytes for read/write (default: 500KB)
                                             # Applies to: text files, SVG files
                                             # Reduced from 10MB to prevent context window explosions
export PATCHPAL_MAX_IMAGE_SIZE=10485760      # Maximum image file size in bytes (default: 10MB)
                                             # Applies to: PNG, JPG, GIF, BMP, WEBP (not SVG)
                                             # Images are formatted as multimodal content, bypassing tool output limits
                                             # Vision APIs resize images automatically, so 1-2MB is optimal
export PATCHPAL_MAX_DOC_IMAGES=10            # Maximum images per read_file(include_images=True) call on a
                                             # PDF/DOCX/PPTX (default: 10). Each image is ~1,000-1,500 tokens.
                                             # With Anthropic models, keep it at 18 or below: larger results
                                             # can exceed the prompt cache's 20-block lookback and cause a
                                             # cache miss on the cached conversation
export PATCHPAL_MAX_TOOL_OUTPUT_LINES=2000   # Maximum lines per tool output (default: 2000)
                                             # Prevents any single tool from dominating context
export PATCHPAL_MAX_TOOL_OUTPUT_CHARS=100000 # Maximum characters per tool output (default: 100K)
                                             # Applied after tool execution to all tool results
                                             # Character-based (not bytes) to avoid breaking Unicode
export PATCHPAL_READ_ONLY=true               # Prevent ALL file modifications (default: false)
                                             # Useful for: code review, exploration, security audits
export PATCHPAL_ALLOW_SENSITIVE=true         # Allow access to .env, credentials (default: false - blocked)
                                             # Only enable with test/dummy credentials
export PATCHPAL_RESTRICT_TO_REPO=true        # Restrict file access to repository only (default: false)
                                             # Prevents reading/writing files outside the repository directory
                                             # Useful for: preventing PII leakage from external files
                                             # Examples of blocked paths: /tmp/file.txt, ~/Documents/notes.txt, ../../etc/passwd

# Command Safety
export PATCHPAL_ALLOW_SUDO=true              # Allow sudo/privilege escalation (default: false - blocked)
                                              # ⚠️  WARNING: Only enable in trusted, controlled environments
export PATCHPAL_SHELL_TIMEOUT=60             # Shell command timeout in seconds (default: 30)

# Output Filtering
export PATCHPAL_FILTER_OUTPUTS=true          # Filter verbose command outputs (default: true)
                                              # Only applies to specific commands: test runners, git log, build tools
                                              # Patterns matched: pytest, npm test, git log, pip install, cargo build, etc.
                                              # Shows only failures, errors, and summaries for matched commands
                                              # Can save 75%+ on output tokens for verbose commands
                                              # All other commands return full output
export PATCHPAL_MAX_OUTPUT_LINES=500         # Max lines of shell output (default: 500)
                                              # Applied to ALL shell commands to prevent context flooding
                                              # If output exceeds this, shows first/last portions with truncation notice
```

### Operational Controls

```bash
# Logging & Auditing
export PATCHPAL_AUDIT_LOG=false              # Log operations to ~/.patchpal/repos/<repo-name>/audit.log (default: true)
export PATCHPAL_AUDIT_LOG_FULL=true          # Log prompts and responses in full, without truncation (default: false)
export PATCHPAL_AUDIT_USER=alice             # User name recorded in the audit log (default: USER/USERNAME/LOGNAME; set to the host user by patchpal-sandbox)
                                              # Also lifts the secondary length cap on logged tool parameters.
                                              # Note: tool parameters are still summarized at the call site (e.g.
                                              # commands/paths are abbreviated), so this does not capture complete
                                              # tool arguments. For research/analysis use cases; may produce large logs.
export PATCHPAL_ENABLE_BACKUPS=true          # Auto-backup files before modification (default: false)

# Streaming Output
export PATCHPAL_STREAM_OUTPUT=false          # Disable streaming progress indicator (default: true - enabled)
                                              # When enabled, shows animated spinner + token counter during LLM API calls
                                              # Helps detect when LLM is hanging vs. actively generating
export PATCHPAL_SHOW_REASONING=true          # Print reasoning (thinking) text live, in dim text (default: false)
                                              # For reasoning models (gpt-oss, Qwen3, LFM, etc.); requires streaming.
                                              # Display only - PATCHPAL_CAPTURE_REASONING controls pass-back

# Resource Limits
export PATCHPAL_MAX_OPERATIONS=10000         # Max operations per session (default: 10000)
export PATCHPAL_MAX_ITERATIONS=150           # Max agent iterations per task (default: 100)
                                              # Increase for complex multi-file tasks
export PATCHPAL_LLM_TIMEOUT=300              # LLM API timeout in seconds (default: 300 = 5 minutes)
                                              # Prevents indefinite stalls when API is unresponsive
export PATCHPAL_EMPTY_RETRY_MAX=2            # Retries when the model returns an empty response (default: 2)
                                              # An empty response = no content AND no tool calls.
                                              # Seen with some local models/engines due to inference
                                              # parsing/template bugs, e.g. GPT-OSS-120B on vLLM
                                              # (harmony parsing) and Gemma4 MoE on older Ollama.
                                              # Often triggers after a tool result or on long prompts;
                                              # a re-prompt usually recovers. After retries are
                                              # exhausted, a "NO_RESPONSE:" message is returned.
                                              # Set to 0 to disable retries.
```

### Context Window Management

```bash
# Auto-Compaction
export PATCHPAL_DISABLE_AUTOCOMPACT=true     # Disable auto-compaction (default: false - enabled)
export PATCHPAL_COMPACT_THRESHOLD=0.80       # Trigger compaction at % full (default: 0.80 = 80%)

# Context Limits
export PATCHPAL_CONTEXT_LIMIT=100000         # Override model's context limit (for testing, or to match
                                              # a local server's window, e.g. OLLAMA_CONTEXT_LENGTH)
                                              # Leave unset to use model's actual capacity

# Pruning Controls
export PATCHPAL_PROACTIVE_PRUNING=true       # Prune tool outputs after calls when > PRUNE_PROTECT (default: true)
                                              # Uses intelligent summarization to preserve context
export PATCHPAL_PRUNE_PROTECT=40000          # Keep last N tokens of tool outputs (default: 40000)
export PATCHPAL_PRUNE_MINIMUM=20000          # Minimum tokens to prune (default: 20000)

# Small Context Windows (TinyAgent)
export PATCHPAL_SMALL_CONTEXT_THRESHOLD=65536 # Use TinyAgent automatically for context windows <= N tokens
                                              # (default: 65536; set to 0 to disable automatic selection)
export PATCHPAL_TINY_MODE=true               # Force TinyAgent on (true) or off (false)
                                              # Leave unset to choose automatically by context size
export PATCHPAL_MAX_HANDOFFS_PER_TURN=5       # TinyAgent: stop a turn after N compactions without a
                                              # new user message (default: 5; 0 = unlimited)
```

See [Small Context Windows](context-management.md#small-context-windows-tinyagent) for details.

### Prompt Caching

For models that support prompt caching (Anthropic Claude, including via AWS Bedrock),
PatchPal keeps a stable prefix — the system prompt, tool definitions, and recent
conversation — in the provider's prompt cache. Cache **reads** are far cheaper than
re-sending (writing) the prefix, so maximizing the cache **hit rate** directly lowers
cost. These settings only do work on providers with priced, refreshable caching; they
are safe no-ops elsewhere (e.g. OpenAI's automatic caching and local models).

```bash
# Cache Warming
export PATCHPAL_CACHE_WARMING=idle           # Keep the cached prefix alive by replaying
                                              # the last request with a 1-token output cap
                                              # just before the TTL expires, turning would-be
                                              # cache misses (full-price prefix re-writes)
                                              # into cheap reads. Modes:
                                              #   idle (default) - warm between turns while
                                              #     waiting on you (covers "walked away from
                                              #     the desk") AND during active turns. Best
                                              #     for interactive use.
                                              #   streaming - warm only during active multi-step
                                              #     turns. Rarely fires under default ~30s tool
                                              #     timeouts (each LLM call already refreshes the
                                              #     cache); only useful when a single tool blocks
                                              #     longer than the TTL (raised PATCHPAL_SHELL_TIMEOUT,
                                              #     slow MCP/browser step, or a slow ask_user reply).
                                              #   off - disable cache warming entirely
export PATCHPAL_CACHE_WARMING_MIN_SAVINGS=0.05  # Minimum expected USD savings required before
                                                 # a warming replay fires (default: 0.05).
                                                 # Warming is skipped when the math doesn't
                                                 # justify it, so small prompts never warm.

# Cache TTL / Retention
export PATCHPAL_CACHE_TTL=5m                  # Prompt cache retention (default: 5m):
                                              #   5m - default ephemeral cache (~1.25x write cost)
                                              #   1h - extended 1-hour TTL (opt-in). Writes cost
                                              #        ~2x but avoid full re-writes when turns are
                                              #        spaced >5 min apart. Only helps slow,
                                              #        widely-spaced sessions; NOT recommended as a
                                              #        default because it raises write cost on every
                                              #        call regardless of cadence.
```

!!! warning "1h TTL works on the Anthropic-native API only — not Bedrock"
    The `ttl: "1h"` directive is part of Anthropic's native API spec. **AWS Bedrock uses a
    different prompt-caching format and ignores (or rejects) the `ttl` field**, silently
    falling back to the 5-minute TTL (see
    [BerriAI/litellm#17250](https://github.com/BerriAI/litellm/issues/17250)). PatchPal
    therefore only emits `ttl: "1h"` for `anthropic/...` models and prints a warning if you
    set `PATCHPAL_CACHE_TTL=1h` on a Bedrock model. On Bedrock, use **cache warming**
    (especially `PATCHPAL_CACHE_WARMING=idle`) to survive gaps longer than 5 minutes.

!!! tip "Which should I use?"
    The default (`idle`) is the right choice for most interactive sessions: it keeps the
    cache alive across the gaps between turns (where the real multi-minute waits happen) and
    pays a tiny read cost *only when it saves money*. `streaming` mode rarely fires under the
    default ~30s tool timeouts and is mainly for turns that stall on a single long-running
    tool. Reach for `PATCHPAL_CACHE_TTL=1h` only when using the **Anthropic-native API** and
    your turns are consistently more than 5 minutes apart (e.g. slow manual review between
    prompts), since the 1-hour TTL pays a ~2x write premium on every call.

### MCP (Model Context Protocol) Integration

```bash
# Enable/Disable MCP Tools
export PATCHPAL_ENABLE_MCP=false             # Disable MCP tool loading (default: true - enabled)
                                              # Useful for: testing, faster startup, minimal environments
                                              # Note: MCP tools are loaded dynamically from ~/.patchpal/config.json
```

### Tool Selection

#### Minimal Tools Mode

```bash
# Limit to Essential Tools Only
export PATCHPAL_MINIMAL_TOOLS=true           # Enable minimal tools mode (default: false)
                                              # Limits agent to 5 essential tools: read_file, read_lines, edit_file, write_file, run_shell
                                              # (plus web_search and web_fetch if PATCHPAL_ENABLE_WEB=true)
                                              # Recommended for: local models <20B params, models that struggle with tool selection
                                              # Improves: decision speed (2-3s vs 10-30s), tool accuracy (~95% vs ~60%)
                                              # Trade-off: No code_structure, TODO tools, etc.
```

For context windows of 64K or less, [TinyAgent](context-management.md#small-context-windows-tinyagent) uses this tool set by default.

#### Limiting Available Tools (enabled_tools)

For fine-grained control over which built-in tools are available to the agent, use `enabled_tools`:

**Via Environment Variable (for CLI usage):**
```bash
# Limit to specific tools (whitelist)
export PATCHPAL_ENABLED_TOOLS="read_file,read_lines,code_structure,get_repo_map"
patchpal

# Read-only agent (no modifications)
export PATCHPAL_ENABLED_TOOLS="read_file,read_lines,code_structure"
patchpal

# Lightweight read-only with search (uses optional tools)
export PATCHPAL_ENABLED_TOOLS="read_file,read_lines,find,grep"
patchpal

# Code editor (no shell access)
export PATCHPAL_ENABLED_TOOLS="read_file,edit_file,write_file"
patchpal

# Research assistant (web + reading)
export PATCHPAL_ENABLED_TOOLS="read_file,web_search,web_fetch"
patchpal
```

**Via Python API (for programmatic use):**
```python
from patchpal import create_agent

# Read-only analysis agent
agent = create_agent(
    enabled_tools=["read_file", "read_lines", "code_structure", "get_repo_map"]
)

# Lightweight read-only with search (uses optional tools)
agent = create_agent(
    enabled_tools=["read_file", "read_lines", "find", "grep"]
)

# Code editor agent (no shell commands)
agent = create_agent(
    enabled_tools=["read_file", "read_lines", "edit_file", "write_file"]
)

# Research assistant
agent = create_agent(
    enabled_tools=["read_file", "web_search", "web_fetch"]
)

# Custom tools are always added on top of enabled_tools
def my_calculator(x: int, y: int) -> str:
    """Add two numbers."""
    return str(x + y)

agent = create_agent(
    enabled_tools=["read_file"],  # Only this built-in tool
    custom_tools=[my_calculator]   # Plus custom tool
)
```

**Available Built-in Tools:**
- `read_file` - Read file contents (text, images, PDFs, etc.)
- `read_lines` - Read specific lines from a file
- `write_file` - Write complete file contents
- `edit_file` - Edit files using find/replace
- `code_structure` - Analyze code structure (AST parsing)
- `get_repo_map` - Generate repository overview
- `run_shell` - Execute shell commands
- `grep` - Pattern search in files (disabled by default; shell commands preferred for most cases)
- `find` - Find files by pattern or list directory contents (disabled by default; faster than get_repo_map for simple file listing)
- `web_search` - Search the web
- `web_fetch` - Fetch content from URLs
- `list_skills` - List available skills
- `use_skill` - Invoke a skill
- `todo_add`, `todo_list`, `todo_complete`, `todo_update`, `todo_remove`, `todo_clear` - Task management
- `ask_user` - Ask user for input/clarification

**Note:** The `grep` and `find` tools are disabled by default but can be explicitly enabled via `enabled_tools`. They provide lightweight search and navigation without requiring `run_shell` access or expensive code parsing (`get_repo_map`), making them ideal for read-only agents exploring codebases.

**Precedence:**
1. `enabled_tools` parameter (Python API - highest priority)
2. `PATCHPAL_ENABLED_TOOLS` environment variable (CLI)
3. `PATCHPAL_ENABLE_WEB` / `PATCHPAL_MINIMAL_TOOLS` (broader filters)

**Use Cases:**
- **Security**: Limit agent capabilities in production environments
- **Specialization**: Create focused agents for specific tasks (read-only, editor-only, etc.)
- **Testing**: Control agent behavior in test environments
- **User Control**: Let end-users configure agent permissions

**Note:** The `enabled_tools` parameter/variable overrides `PATCHPAL_ENABLE_WEB` and `PATCHPAL_MINIMAL_TOOLS`. If you specify `enabled_tools`, you get exactly those tools (plus any custom tools).

### Web Tools

```bash
# Enable/Disable Web Access
export PATCHPAL_ENABLE_WEB=false             # Disable web search/fetch for air-gapped environments (default: true)
                                              # Note: disabling web also disables browser tools

# Enable/Disable Browser Automation Tools
export PATCHPAL_ENABLE_BROWSER=false         # Disable browser tools (Playwright/Chromium) while keeping
                                              # web_search/web_fetch (default: true)
                                              # Browser tools also require Playwright to be installed and
                                              # PATCHPAL_ENABLE_WEB=true
export PATCHPAL_BROWSER_HEADLESS=true        # Run the browser without a window (default: false, a visible
                                              # window you can watch). Use on servers, in containers and
                                              # anywhere else without a display

# SSL Certificate Verification
# For web_search and web_fetch (requests/DDGS-based):
export PATCHPAL_VERIFY_SSL=true              # SSL verification for web requests (default: true)
                                              # Set to 'false' to disable (not recommended for production)
                                              # Or set to path of CA bundle file for corporate certificates
                                              # Auto-detects SSL_CERT_FILE and REQUESTS_CA_BUNDLE if not set
                                              # Examples:
                                              #   export PATCHPAL_VERIFY_SSL=false  # Disable verification
                                              #   export PATCHPAL_VERIFY_SSL=/path/to/ca-bundle.crt  # Custom CA bundle
                                              #   (Leave unset to auto-detect from SSL_CERT_FILE/REQUESTS_CA_BUNDLE)
#
# For browser tools (Playwright/Chromium): the launched browser does NOT honor
# NODE_EXTRA_CA_CERTS / SSL_CERT_FILE / REQUESTS_CA_BUNDLE for page navigation.
# Chromium validates page certificates against the OS/NSS trust store, so to
# trust a corporate/self-signed CA you must import it into the NSS DB Chromium
# reads on Linux (needs libnss3-tools). The NSS DB is $HOME/.local/share/pki/nssdb
# on Chromium M146+, or $HOME/.pki/nssdb on older versions (used if it exists):
#   certutil -d sql:$HOME/.local/share/pki/nssdb -A -t "C,," -n corp-ca -i /path/to/corp-ca.pem
# See docs/features/tools.md ("TLS / Certificate Handling") for full steps,
# including how to import a multi-cert REQUESTS_CA_BUNDLE.
# To bypass browser certificate validation entirely (accept any cert):
export PATCHPAL_BROWSER_IGNORE_HTTPS_ERRORS=false  # Set 'true' to ignore browser cert errors
                                                    # (PATCHPAL_VERIFY_SSL=false also enables this)

# Web Request Limits
export PATCHPAL_WEB_TIMEOUT=60               # Web request timeout in seconds (default: 30)
export PATCHPAL_MAX_WEB_SIZE=10485760        # Max web content size in bytes (default: 5MB)
                                              # Character limits are controlled by PATCHPAL_MAX_TOOL_OUTPUT_CHARS
```

### Custom System Prompt

```bash
export PATCHPAL_SYSTEM_PROMPT=~/.patchpal/my_prompt.md  # Use custom system prompt
                                                          # File can use template variables: {platform_info}, {web_usage}
                                                          # Useful for: custom behavior, team standards, domain-specific instructions
```

How each agent uses it:

- **Standard agent:** the file replaces the built-in system prompt.
- **TinyAgent:** the file replaces the base prompt, and TinyAgent still adds its small-context section (working directory, reading guidance, tool output limits) after it. This applies whenever the CLI switches to TinyAgent automatically. See [Small Context Windows](context-management.md#small-context-windows-tinyagent).
- **ReAct agent:** not affected; it always uses its built-in prompt. To customize it, pass `custom_instructions` from the Python API (see [ReAct Mode](models/local-models.md#react-mode-for-models-without-function-calling)).

### Configuration Examples

**Air-Gapped Environment (Offline, No Web Access):**
```bash
export PATCHPAL_ENABLE_WEB=false
patchpal --model hosted_vllm/openai/gpt-oss-120b
```

**Reasoning Model with High Effort:**
```bash
export PATCHPAL_MODEL=ollama_chat/gpt-oss:120b
export PATCHPAL_LITELLM_KWARGS='{"reasoning_effort": "high"}'
patchpal
```

**Maximum Security:**
```bash
# Single flag for all security restrictions
patchpal --maximum-security
# Enables: permission for all ops, repo-only access, web disabled
```

**Read-Only Mode (No File Modifications):**
```bash
export PATCHPAL_READ_ONLY=true
patchpal
# Agent can read files and run commands but cannot modify files
```

**Testing Context Management:**
```bash
export PATCHPAL_CONTEXT_LIMIT=10000          # Small limit to trigger compaction quickly
export PATCHPAL_COMPACT_THRESHOLD=0.70       # Trigger at 70% instead of 80%
export PATCHPAL_PRUNE_PROTECT=500            # Keep only last 500 tokens
patchpal
```

**Autonomous Mode (Trusted Environment Only):**
```bash
export PATCHPAL_REQUIRE_PERMISSION=false     # ⚠️  Disables all permission prompts
export PATCHPAL_MAX_ITERATIONS=200           # Allow longer runs
patchpal
```

**Autopilot Mode (CI/CD Integration):**
```bash
export PATCHPAL_AUTOPILOT_CONFIRMED=true     # Skip autopilot safety confirmation (default: false)
                                              # ⚠️  Only use in CI/CD or automation contexts
                                              # Autopilot mode allows continuous iterative execution
patchpal-autopilot --prompt "Implement feature X"
```

**Image Analysis with Vision Models:**
```bash
# Anthropic/Claude (5MB limit via Bedrock or Direct API)
export PATCHPAL_MODEL=anthropic/claude-3-5-sonnet-20241022
patchpal

# OpenAI/GPT-4o (20MB limit)
export PATCHPAL_MODEL=openai/gpt-4o
patchpal

# Both work the same way from user perspective:
You: Look at screenshot.png and explain what's wrong

# The agent automatically:
# - Detects the model provider
# - Formats images appropriately:
#   * Anthropic: multimodal content in tool results
#   * OpenAI: images injected as user messages (API workaround)

# For images exceeding provider limits, increase PatchPal's limit:
export PATCHPAL_MAX_IMAGE_SIZE=$((20*1024*1024))  # 20MB

# Tip: Use compressed images (1-2MB) for faster processing
# Vision APIs resize large images automatically anyway

# Block images for non-vision models (or for privacy):
export PATCHPAL_BLOCK_IMAGES=true                # Replace images with text placeholders (default: false)
                                                 # Useful for:
                                                 # - Non-vision models (gpt-3.5-turbo, claude-instant, local models)
                                                 # - Privacy compliance (prevent image data from being sent)
                                                 # Images are replaced with: "[Image blocked - PATCHPAL_BLOCK_IMAGES=true...]"
```
