
# Safety

The agent operates with a security model inspired by Claude Code:

- **Permission system**: User approval required for shell commands (except harmless read-only commands like `ls` and `grep`) and file modifications (can be customized)
- **Write boundary enforcement**: Write operations restricted to repository (matches Claude Code)
    - Read operations allowed anywhere (system files, libraries, debugging, automation)
    - Write operations outside repository require explicit permission
- **Privilege escalation blocking**: Platform-aware blocking of privilege escalation commands
    - Unix/Linux/macOS: `sudo`, `su`
    - Windows: `runas`, `psexec`
- **Dangerous pattern detection**: Blocks patterns like `> /dev/sda`, `rm -rf /`, `| dd`
- **Timeout protection**: Shell commands timeout after 30 seconds

### Sandboxed Environment (patchpal-sandbox)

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

**Benefits:**

- Complete isolation from your host system
- Network isolation support for air-gapped environments
- Safe environment for testing untrusted code or prompts
- Prevents any accidental or malicious access to files outside the repository
- Ideal for compliance-driven environments or working with sensitive codebases

### Security Guardrails ✅ FULLY ENABLED

PatchPal includes comprehensive security protections enabled by default:

**Critical Security:**

- **Permission prompts**: Agent asks for permission before executing commands or modifying files (like Claude Code)
- **Sensitive file protection**: Blocks access to `.env`, credentials, API keys
- **File size limits**: Prevents OOM and context explosions with configurable size limits (500KB default)
- **Binary file detection**: Blocks reading non-text files
- **Critical file warnings**: Warns when modifying infrastructure files (package.json, Dockerfile, etc.)
- **Read-only mode**: Optional mode that prevents all modifications
- **Command timeout**: 30-second timeout on shell commands
- **Pattern-based blocking**: Blocks dangerous command patterns (`> /dev/sda`, `rm -rf /`, etc.)
- **Write boundary protection**: Requires permission for write operations

**Operational Safety:**

- **Operation audit logging**: All file operations and commands logged to `~/.patchpal/repos/<repo-name>/audit.log` (enabled by default)
    - Includes user prompts to show what triggered each operation
    - Rotates at 10 MB with 3 backups (40 MB total max)
- **Command history**: User commands saved to `~/.patchpal/repos/<repo-name>/history.txt` (last 1000 commands)
    - Clean, user-friendly format for reviewing past interactions
- **Automatic backups**: Optional auto-backup of files to `~/.patchpal/repos/<repo-name>/backups/` before modification
- **Resource limits**: Configurable operation counter prevents infinite loops (10000 operations default)
- **Git state awareness**: Warns when modifying files with uncommitted changes

See the [Configuration](https://github.com/amaiya/patchpal?tab=readme-ov-file#configuration) section for all available `PATCHPAL_*` environment variables to customize security, permissions, logging, and more.

**Permission System:**

When the agent wants to execute a command or modify a file, you'll see a prompt like:

```
================================================================================
Run Shell
--------------------------------------------------------------------------------
   pytest tests/test_cli.py -v
--------------------------------------------------------------------------------

Do you want to proceed?
  1. Yes
  2. Yes, and don't ask again this session for 'pytest' commands in /path/to/repo
  3. No, and tell me what to do differently

Choice [1-3]:
```

- Option 1: Allow this one operation
- Option 2: Allow for the rest of this session (like Claude Code - resets when you restart PatchPal)
- Option 3: Cancel the operation

**Advanced:** You can manually edit `~/.patchpal/repos/<repo-name>/permissions.json` to grant persistent permissions across sessions.

**Example permissions.json:**

```json
{
  "run_shell": ["pytest", "npm", "git"],
  "write_file": true,
  "edit_file": ["config.py", "settings.json"]
}
```

Format:

- `"tool_name": true` - Grant all operations for this tool (no more prompts)
- `"tool_name": ["pattern1", "pattern2"]` - Grant only specific patterns (e.g., specific commands or file names)

## Regulated Environments

This section covers credential protection, human-in-the-loop approvals, and audit logging in more detail. For container isolation and network egress control, see [Sandbox Mode](usage/sandbox.md) and its [Network Restrictions](usage/sandbox.md#network-restrictions) section.

### Credential Protection

The file tools (such as `read_file` and `edit_file`) refuse to open sensitive files, including `.env`, `credentials.json`, `.aws/credentials`, and `.ssh/id_rsa`, unless `PATCHPAL_ALLOW_SENSITIVE=true` is set (see [Configuration](configuration.md)). Shell commands that name these files always ask for approval, even read-only ones like `cat`. Blocked attempts are recorded in the [audit log](#audit-logging).

!!! tip "Keep credentials out of the workspace"
    Run the sandbox from a directory without `.env` files, including in git
    history, and pass credentials as
    [short-lived tokens](usage/sandbox.md#aws-bedrock-with-sso-adfs). Values
    passed with `--env-file` or `-e` are environment variables inside the
    container (see [Security Considerations](usage/sandbox.md#security-considerations)).

### Human-in-the-Loop Approvals

The approval prompts described under **Permission System** above are on by default in interactive mode. Each decision (approved once, approved for the session, or rejected) is written to the [audit log](#audit-logging).

To reduce approval fatigue, a fixed list of common read-only commands (such as `ls`, `grep`, and `git status`) and test commands (such as `pytest`) run without a prompt. Each command in a chain or pipeline is checked separately, a command that writes to a file or uses `$(...)` still prompts, and every auto-approved command is recorded in the audit log.

If your regulations don't require approvals, turn them off:

```bash
export PATCHPAL_REQUIRE_PERMISSION=false
```

[Autopilot Mode](usage/autopilot.md) turns them off automatically. To go the other way and require approval for every operation, including reads, see [Maximum Security Mode](models/offline-deployment.md#maximum-security-mode).

Turning approvals off doesn't turn off command blocking. Privilege escalation commands (`sudo`, `su`, `doas` on Linux and macOS; `runas`, `psexec` on Windows) and dangerous patterns (such as `rm -rf /`) are blocked either way, and each attempt is logged. Only `PATCHPAL_ALLOW_SUDO=true` turns blocking off (see [Configuration](configuration.md)).

### Audit Logging

The audit log is described under **Operational Safety** above. Each entry is a JSON object with these fields:

| Field | Contents |
|-------|----------|
| `timestamp` | UTC time of the event |
| `session_id` | Unique ID for the agent session |
| `user` | User name, from `PATCHPAL_AUDIT_USER`, `USER`, `USERNAME`, or `LOGNAME` (first one set). `patchpal-sandbox` sets `PATCHPAL_AUDIT_USER` to the host user |
| `event_type` | `SESSION_START`, `USER_PROMPT`, `TOOL_EXECUTION`, `ACTION_APPROVED`, `ACTION_BLOCKED`, `ACTION_RESULT`, `AGENT_RESPONSE`, or `SESSION_END` |
| `tool_name`, `parameters`, `description` | The proposed action and its arguments |
| `approval_type`, `reason`, `outcome` | How the action was approved or why it was blocked, and whether it succeeded |
| `prev_hash`, `hash` | Hash chain (see below) |

Prompts and responses are cut to 1,000 characters and tool arguments, including shell commands, to 200, unless `PATCHPAL_AUDIT_LOG_FULL=true` is set (see [Configuration](configuration.md)). Prompts and responses are logged by `agent.run()`, so they're recorded the same way whether you use the CLI, autopilot or the [Python API](usage/python-api.md). For skills, the CLI logs what you typed (`/skill args`), not the expanded instructions; from Python, pass `audit_prompt=` to `agent.run()` to do the same.

**Tamper evidence.** Each entry includes a SHA-256 hash of its contents and the hash of the entry before it, so each session forms one chain. The chain ends with a `SESSION_END` entry, which is logged when PatchPal exits, including when it's used from Python. To check the chains, run this script (change `<repo-name>`):

```python
from pathlib import Path

from patchpal.tools.audit import verify_audit_log

log_file = Path.home() / ".patchpal/repos/<repo-name>/audit.log"
for result in verify_audit_log(log_file):  # also reads rotated audit.log.1 to .3
    if result["status"] != "ok":
        print(result["session_id"], result["status"], result["error"])
```

Each session is reported with one of these statuses:

- `ok`: the chain is intact and ends with `SESSION_END`.
- `broken`: an entry was edited or removed, or the start of the session was deleted by log rotation.
- `incomplete`: the chain is intact but doesn't end with `SESSION_END`. Entries were removed from the end, the process was killed before it could log the end, or the session is still running. Sessions logged by older PatchPal versions, which didn't always log `SESSION_END`, are often reported this way.

### Tips

!!! tip "Turn on network isolation"
    Start the sandbox with `--restrict-network` to block all outbound traffic
    except the model endpoint (see
    [Network Restrictions](usage/sandbox.md#network-restrictions)). It also
    turns off the web tools. Without the sandbox, set `PATCHPAL_ENABLE_WEB=false`
    to turn them off.

!!! tip "Limit reads outside the sandbox"
    This is only needed when you run PatchPal without the sandbox, since the
    container already limits reads to what's mounted. Set
    `PATCHPAL_RESTRICT_TO_REPO=true` to keep the file tools inside the
    repository (it's on by default in [autopilot](usage/autopilot.md)). Shell
    commands can still read outside it, so keep approvals on.

<!--**Test coverage:** 131 tests including 38 dedicated security tests and 11 skills tests-->
