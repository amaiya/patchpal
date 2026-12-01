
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

<!--**Test coverage:** 131 tests including 38 dedicated security tests and 11 skills tests-->
