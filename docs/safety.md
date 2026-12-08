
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

This section covers credential protection, human-in-the-loop approvals, and audit logging in more detail, including where each control stops. For container isolation and network egress control, see [Sandbox Mode](usage/sandbox.md) and its [Network Restrictions](usage/sandbox.md#network-restrictions) section.

### Credential Protection

The file tools (such as `read_file` and `edit_file`) refuse to open sensitive files, including `.env`, `credentials.json`, `.aws/credentials`, and `.ssh/id_rsa`, unless `PATCHPAL_ALLOW_SENSITIVE=true` is set (see [Configuration](configuration.md)). Blocked attempts are recorded in the [audit log](#audit-logging).

This check has limits:

- It applies to the file tools only. A shell command such as `cat .env` isn't blocked by it. In interactive mode, the command still needs approval.
- Values passed into the sandbox with `--env-file` or `-e` are environment variables inside the container. See [Security Considerations](usage/sandbox.md#security-considerations).

To keep the agent from reading `.env` files, keep them out of the workspace, including out of git history. Run the sandbox from a directory without them, and pass credentials as [short-lived tokens](usage/sandbox.md#aws-bedrock-with-sso-adfs) instead.

### Human-in-the-Loop Approvals

The approval prompts described under **Permission System** above are on by default in interactive mode. Each decision (approved once, approved for the session, or rejected) is written to the [audit log](#audit-logging).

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

Prompts and responses are cut to 1,000 characters and tool arguments, including shell commands, to 200, unless `PATCHPAL_AUDIT_LOG_FULL=true` is set (see [Configuration](configuration.md)).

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

The audit log has these limits:

- **Tampering is detected, not prevented.** Removing a whole session isn't detected. The hashes use no secret key, so anyone who can write to the file can also rebuild a valid chain.
- **The agent can write to the log in the sandbox.** `patchpal-sandbox` mounts `~/.patchpal` into the container with write access, and the agent runs as root inside it. To keep logs out of the agent's reach, send them to a separate log store.
- **The user name isn't verified.** It comes from an environment variable.
- **Some lines aren't hash-chained.** Session statistics (LLM calls, tokens, cost) at exit and warnings such as failed backups are logged as plain text. Logs from older PatchPal versions are entirely plain text. `verify_audit_log` skips these lines.

### Other Limits

- **Network isolation must be turned on.** Without `--restrict-network`, the sandbox allows all outbound traffic. Web tools are on unless `PATCHPAL_ENABLE_WEB=false` is set.
- **Reads aren't limited to the repository.** The agent can read any file it can see. In the sandbox, that's the working directory and anything else mounted into the container.

<!--**Test coverage:** 131 tests including 38 dedicated security tests and 11 skills tests-->
