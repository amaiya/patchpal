"""Permission management for PatchPal tool execution."""

import json
from functools import wraps
from pathlib import Path
from typing import Optional

from patchpal.config import config

# The "Needs approval" list in shell prompts: at most this many commands, each shortened
_MAX_LISTED = 6
_MAX_COMMAND_CHARS = 60


def _shorten(text: str, limit: int = _MAX_COMMAND_CHARS) -> str:
    """One line of at most limit characters, with "..." if cut."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


class PermissionManager:
    """Manages user permissions for tool execution."""

    def __init__(self, repo_dir: Path):
        """Initialize permission manager.

        Args:
            repo_dir: Path to the repository-specific patchpal directory
        """
        self.repo_dir = repo_dir
        self.permissions_file = repo_dir / "permissions.json"
        self.session_grants = {}  # In-memory grants for this session
        self.persistent_grants = self._load_persistent_grants()

        # Check if permissions are globally disabled
        # Using streaming mode in CLI allows permissions to work properly
        self.enabled = config.REQUIRE_PERMISSION

        # Auto-grant harmless read-only commands in all modes EXCEPT maximum security
        # Since these replace dedicated tools that were removed (replaced by find tool, etc.),
        # they should work seamlessly. However, in maximum security mode (--maximum-security),
        # we require explicit permission for ALL operations including harmless commands.
        from patchpal.tools.common import get_require_permission_for_all

        if not get_require_permission_for_all():
            self._grant_harmless_commands()

    def _load_persistent_grants(self) -> dict:
        """Load persistent permission grants from file."""
        if self.permissions_file.exists():
            try:
                with open(
                    self.permissions_file,
                    "r",
                    encoding="utf-8",
                    errors="surrogateescape",
                    newline=None,
                ) as f:
                    return json.load(f)
            except (json.JSONDecodeError, IOError):
                return {}
        return {}

    def _save_persistent_grants(self):
        """Save persistent permission grants to file."""
        try:
            with open(
                self.permissions_file, "w", encoding="utf-8", errors="surrogateescape", newline="\n"
            ) as f:
                json.dump(self.persistent_grants, f, indent=2)
        except IOError as e:
            print(f"Warning: Could not save permissions: {e}")

    def _grant_harmless_commands(self):
        """Auto-grant harmless read-only commands in all modes.

        These commands replace dedicated tools that were removed (replaced by find tool)
        to reduce redundancy. Since those tools didn't require permissions, their shell
        equivalents shouldn't either.

        SECURITY NOTE: Environment variable commands (env, printenv, set, Get-Variable)
        are NOT in this list because they can expose API keys and secrets loaded from
        .env files. While we block reading .env files directly, we must also block
        reading the environment variables that were loaded from them.
        """
        # Check if web tools are enabled
        web_tools_enabled = config.ENABLE_WEB

        # List of command patterns that are always safe (read-only, no side effects)
        harmless_patterns = [
            # ============================================================================
            # Linux/macOS/Unix Commands
            # ============================================================================
            # Search/grep
            "grep",
            "egrep",
            "fgrep",
            # File finding
            "find",
            # Directory listing
            "ls",
            # File reading/paging (a redirect to a file or a $(...) is still asked every time)
            "cat",
            "head",
            "tail",
            "sed -n",  # Stream editor (read-only display mode: sed -n 'Np')
            "less",
            # File/text processing
            "wc",
            "file",
            "stat",
            "awk",  # Text processing (read-only when not using -i)
            "tr",
            "cut",
            # Command/path info
            "which",
            "whereis",
            # Current directory
            "pwd",
            # Printing text (a redirect to a file or a $(...) is still asked every time)
            "echo",
            "printf",
            # Waiting
            "sleep",
            # Conditions ([ -f x ], [[ ... ]], test -d x): they only check, never change
            "[",
            "[[",
            "test",
            # Network diagnostic
            "ifconfig",
            # Disk/system info
            "df",
            "du",
            # Process info
            "ps",
            "top",
            "pgrep",  # Lists matching PIDs only (pkill, which signals, isn't approved)
            # System info
            "uname",
            # ============================================================================
            # Windows Command Prompt (CMD) Commands
            # ============================================================================
            # Search
            "findstr",
            # File finding
            "where",
            # Directory listing
            "dir",
            # File reading/paging
            "more",
            # Current directory
            "cd",  # When used without args (shows current dir on Windows)
            "chdir",
            # Command Prompt info commands
            "help",
            "title",
            "assoc",
            "ftype",
            "doskey /history",
            # Network diagnostic
            "tracert",
            "nslookup",
            "ipconfig",
            # Disk/system info
            "vol",
            # Process info
            "tasklist",
            # System info
            "ver",
            "systeminfo",
            # ============================================================================
            # PowerShell Cmdlets (Windows)
            # ============================================================================
            # PowerShell command wrappers (for commands like: powershell -Command "Get-ChildItem")
            # Note: The actual cmdlet extraction happens in shell_tools.py, but these provide fallback
            "powershell -command",
            "powershell -c",
            "pwsh -command",
            "pwsh -c",
            # Directory/file operations
            "get-childitem",
            "get-item",
            "get-location",
            # File finding (Get-ChildItem with -Recurse is used for searching)
            # Note: Get-ChildItem already listed above serves this purpose
            # Date/time
            "get-date",
            # Process/service info
            "get-process",
            "get-service",
            # System info
            "get-host",
            "get-command",
            "get-alias",
            "get-member",
            "get-help",
            # Search/filter
            "select-string",
            "select-object",
            "where-object",
            # Formatting
            "format-table",
            "format-list",
            "format-wide",
            # Data operations
            "measure-object",
            "compare-object",
            "group-object",
            "sort-object",
            # Path operations
            "test-path",
            "resolve-path",
            "split-path",
            "join-path",
            # PowerShell aliases
            "gci",
            "gi",
            "gl",
            "gps",
            "gsv",
            "gcm",
            "gal",
            "gm",
            "sls",
            "select",
            "where",
            "ft",
            "fl",
            "fw",
            "measure",
            "sort",
            "group",
            # ============================================================================
            # Cross-Platform Commands
            # ============================================================================
            # Directory tree (works on all platforms)
            "tree",
            # Network diagnostic (works on all platforms)
            "ping",
            # System info (works on all platforms)
            "whoami",
            "hostname",
            # Date/time (works on all platforms)
            "date",
            "time",
            # ============================================================================
            # Git Commands (cross-platform)
            # ============================================================================
            "git status",
            "git diff",
            "git log",
            "git show",
            # ============================================================================
            # Test Runners (cross-platform)
            # ============================================================================
            # Python
            "pytest",
            "python -m pytest",
            "python3 -m pytest",
            "unittest",
            "python -m unittest",
            "python3 -m unittest",
            # JavaScript/Node.js
            "npm test",
            "npm run test",
            "yarn test",
            "jest",
            "mocha",
            "vitest",
            # Go
            "go test",
            # Rust
            "cargo test",
            # Ruby
            "rspec",
            "rake test",
            "ruby -I test",
            # Java
            "mvn test",
            "gradle test",
            "./gradlew test",
            # PHP
            "phpunit",
            "composer test",
            # C#/.NET
            "dotnet test",
        ]

        # Only add curl/wget if web tools are enabled (they retrieve data from internet)
        if web_tools_enabled:
            harmless_patterns.extend(["curl", "wget"])

        # Grant session-only permissions for these patterns
        # This way they work through the normal permission flow
        if "run_shell" not in self.session_grants:
            self.session_grants["run_shell"] = []

        # Add harmless patterns if not already granted
        for pattern in harmless_patterns:
            if pattern not in self.session_grants["run_shell"]:
                self.session_grants["run_shell"].append(pattern)

    def _check_grant_list(
        self,
        grant_list,
        tool_name: str,
        pattern: Optional[str] = None,
        full_command: Optional[str] = None,
    ) -> bool:
        """Check if permission matches a grant list.

        Args:
            grant_list: Dictionary of grants to check
            tool_name: Name of the tool (e.g., 'run_shell', 'write_file')
            pattern: Optional pattern for matching (e.g., 'pytest' for pytest commands)
            full_command: Optional full command string (e.g., 'git status' for multi-word matching)

        Returns:
            True if permission matches a grant in the list
        """
        if tool_name not in grant_list:
            return False

        if grant_list[tool_name] is True:  # Granted for all
            return True

        if isinstance(grant_list[tool_name], list):
            # Check pattern match (case-insensitive)
            if pattern:
                pattern_lower = pattern.lower()

                # Extract command name from composite patterns (e.g., "find@/tmp" -> "find")
                # The @ separator is used for cd commands: "command@directory"
                command_name = (
                    pattern_lower.split("@")[0] if "@" in pattern_lower else pattern_lower
                )

                for granted_pattern in grant_list[tool_name]:
                    granted_lower = granted_pattern.lower()
                    # Exact match (check both full pattern and extracted command name)
                    if granted_lower == pattern_lower or granted_lower == command_name:
                        return True
                    # Check if pattern starts with granted pattern (e.g., "grep -l" starts with "grep")
                    # This handles commands with flags extracted by find -exec, xargs, etc.
                    # For single-word granted patterns, check if pattern starts with it + space
                    if " " not in granted_lower and pattern_lower.startswith(granted_lower + " "):
                        return True
                    # Also check command_name for composite patterns
                    if " " not in granted_lower and command_name.startswith(granted_lower + " "):
                        return True

            # Check if the command starts with a granted multi-word pattern (e.g. "git status").
            # full_command must be a single command: run_shell checks each part of a chain
            # separately. Match whole words, so "git status" doesn't match "git statusx".
            if full_command:
                cmd_lower = full_command.strip().lower()
                for granted_pattern in grant_list[tool_name]:
                    granted_lower = granted_pattern.lower()
                    if " " in granted_lower and (
                        cmd_lower == granted_lower or cmd_lower.startswith(granted_lower + " ")
                    ):
                        return True

        return False

    def _check_existing_grant(
        self, tool_name: str, pattern: Optional[str] = None, full_command: Optional[str] = None
    ) -> bool:
        """Check if permission was previously granted.

        Args:
            tool_name: Name of the tool (e.g., 'run_shell', 'write_file')
            pattern: Optional pattern for matching (e.g., 'pytest' for pytest commands)
            full_command: Optional full command string (e.g., 'git status' for multi-word matching)

        Returns:
            True if permission was previously granted
        """
        # Check session grants first
        if self._check_grant_list(self.session_grants, tool_name, pattern, full_command):
            return True

        # Check persistent grants
        if self._check_grant_list(self.persistent_grants, tool_name, pattern, full_command):
            return True

        # Special case: "browser" pattern applies across all browser tools
        # If browser pattern was granted to ANY browser tool, apply to all
        if pattern == "browser":
            browser_tools = [
                "browser_navigate",
                "browser_click",
                "browser_fill",
                "browser_execute_script",
            ]
            for browser_tool in browser_tools:
                if self._check_grant_list(self.session_grants, browser_tool, pattern, full_command):
                    return True
                if self._check_grant_list(
                    self.persistent_grants, browser_tool, pattern, full_command
                ):
                    return True

        return False

    def _grant_permission(
        self, tool_name: str, persistent: bool = False, pattern: Optional[str] = None
    ):
        """Grant permission for a tool.

        Args:
            tool_name: Name of the tool
            persistent: If True, save to disk for future sessions
            pattern: Optional pattern to grant (e.g., 'pytest' for pytest commands)
        """
        if persistent:
            if pattern:
                if tool_name not in self.persistent_grants:
                    self.persistent_grants[tool_name] = []
                if isinstance(self.persistent_grants[tool_name], list):
                    if pattern not in self.persistent_grants[tool_name]:
                        self.persistent_grants[tool_name].append(pattern)
                else:
                    # Already granted for all, no need to add pattern
                    pass
            else:
                self.persistent_grants[tool_name] = True
            self._save_persistent_grants()
        else:
            if pattern:
                if tool_name not in self.session_grants:
                    self.session_grants[tool_name] = []
                if isinstance(self.session_grants[tool_name], list):
                    if pattern not in self.session_grants[tool_name]:
                        self.session_grants[tool_name].append(pattern)
            else:
                self.session_grants[tool_name] = True

    @staticmethod
    def _log(
        tool_name: str,
        description: str,
        outcome: str,
        pattern: Optional[str] = None,
        context: Optional[str] = None,
    ):
        """Write an audit entry: outcome is an approval type, or "user_rejected"."""
        try:
            from patchpal.tools.audit import log_action_approved, log_action_blocked

            kwargs = dict(
                tool_name=tool_name,
                description=description,
                pattern=pattern,
                context={"working_dir": context} if context else None,
            )
            if outcome == "user_rejected":
                log_action_blocked(reason=outcome, **kwargs)
            else:
                log_action_approved(approval_type=outcome, **kwargs)
        except Exception:
            pass  # Don't fail if audit logging fails

    @staticmethod
    def _prompt(tool_name: str, description: str, session_option: Optional[str]) -> str:
        """Show a permission request and return the choice: "1", "2" or "3".

        Args:
            session_option: Text of option 2 ("Yes, and don't ask again ..."), or None
                to offer only 1 and 3
        """
        import sys

        # Use stderr to avoid Rich console capture
        sys.stderr.write("\n" + "=" * 80 + "\n")
        sys.stderr.write(f"\033[1;33m{tool_name.replace('_', ' ').title()}\033[0m\n")
        sys.stderr.write("-" * 80 + "\n")
        sys.stderr.write(description + "\n")
        sys.stderr.write("-" * 80 + "\n")
        sys.stderr.write("\nDo you want to proceed?\n")
        sys.stderr.write("  1. Yes\n")
        if session_option:
            sys.stderr.write(f"  2. {session_option}\n")
        sys.stderr.write("  3. No, and tell me what to do differently\n")
        sys.stderr.flush()

        valid = ("1", "2", "3") if session_option else ("1", "3")
        while True:
            try:
                # The prompt parameter keeps the prompt visible during editing
                choice = input(f"\n\033[1;36mChoice [{'/'.join(valid)}]:\033[0m ").strip()
            except (EOFError, KeyboardInterrupt):
                choice = "3"
            if choice in valid:
                if choice == "3":
                    sys.stderr.write("\n\033[1;31mOperation cancelled.\033[0m\n")
                    sys.stderr.flush()
                return choice
            sys.stderr.write(f"Invalid choice. Please enter {', '.join(valid)}.\n")
            sys.stderr.flush()

    def request_permission(
        self,
        tool_name: str,
        description: str,
        pattern: Optional[str] = None,
        context: Optional[str] = None,
        full_command: Optional[str] = None,
    ) -> bool:
        """Request permission from user to execute a tool.

        For shell command lines, use request_shell_permission, which checks every
        command in a chain or pipeline.

        Args:
            tool_name: Name of the tool (e.g., 'run_shell', 'write_file')
            description: Human-readable description of what will be executed
            pattern: Optional pattern for matching (e.g., 'pytest' for pytest commands, 'python@/tmp' for python in /tmp)
            context: Optional context string for display (e.g., working directory)
            full_command: Optional single shell command (not a chain) for multi-word
                pattern matching (e.g., 'git status --short' matches 'git status')

        Returns:
            True if permission granted, False otherwise
        """
        # If permissions are disabled globally, always grant
        if not self.enabled:
            return True

        if self._check_existing_grant(tool_name, pattern, full_command):
            self._log(tool_name, description, "auto_granted", pattern, context)
            return True

        if not pattern:
            session_option = f"Yes, and don't ask again this session for {tool_name}"
        elif tool_name in ("edit_file", "write_file"):
            # Outside the repo the pattern is a directory ("tmp/"), inside it a file path
            where = "in" if pattern.endswith("/") else "to"
            session_option = f"Yes, and don't ask again this session for edits {where} {pattern}"
        elif tool_name == "run_shell":
            command_name = pattern.split("@")[0]
            display_dir = context or str(Path(".").resolve())
            session_option = f"Yes, and don't ask again this session for '{command_name}' commands in {display_dir}"
        else:
            session_option = f"Yes, and don't ask again this session for '{pattern}'"

        choice = self._prompt(tool_name, description, session_option)
        if choice == "2":
            self._grant_permission(tool_name, persistent=False, pattern=pattern)
        outcome = {"1": "user_approved", "2": "session_granted", "3": "user_rejected"}[choice]
        self._log(tool_name, description, outcome, pattern, context)
        return choice != "3"

    def request_shell_permission(self, cmd: str, parts) -> bool:
        """Request permission to run a shell command line.

        Every command in it must be approved on its own, so an approved first command
        (e.g. "python -m pytest") can't carry the rest of the line ("; git push") past
        the prompt. Asks once, for all the commands that aren't approved yet.

        Args:
            cmd: The full command line (shown to the user)
            parts: Its commands, from patchpal.tools.shell_tools.parse_shell_command

        Returns:
            True if permission granted, False otherwise
        """
        if not self.enabled:
            return True

        description = f"   {cmd}"
        if not parts:
            return self.request_permission("run_shell", description)

        pending = [
            part
            for part in parts
            if not (
                part.auto_grantable
                and self._check_existing_grant("run_shell", part.pattern, part.command)
            )
        ]
        if not pending:
            for part in parts:
                self._log("run_shell", description, "auto_granted", part.pattern, part.working_dir)
            return True

        if len(parts) > 1:
            # The full command is shown above, so keep this list short
            shown = [_shorten(part.command) for part in pending[:_MAX_LISTED]]
            if len(pending) > _MAX_LISTED:
                shown.append(f"and {len(pending) - _MAX_LISTED} more")
            description += "\n   Needs approval: " + ", ".join(shown)

        # A command with a substitution ($(...), backticks) is asked for every time
        grantable = [part for part in pending if part.auto_grantable]
        session_option = None
        if grantable:
            names = ", ".join(dict.fromkeys(f"'{part.name}'" for part in grantable))
            dirs = ", ".join(
                dict.fromkeys(part.working_dir or str(Path(".").resolve()) for part in grantable)
            )
            session_option = f"Yes, and don't ask again this session for {names} commands in {dirs}"

        choice = self._prompt("run_shell", description, session_option)
        if choice == "2":
            for part in grantable:
                self._grant_permission("run_shell", persistent=False, pattern=part.pattern)
        for part in pending:
            if choice == "3":
                outcome = "user_rejected"
            elif choice == "2" and part.auto_grantable:
                outcome = "session_granted"
            else:
                outcome = "user_approved"
            self._log("run_shell", description, outcome, part.pattern, part.working_dir)
        return choice != "3"


def require_permission(tool_name: str, get_description, get_pattern=None):
    """Decorator to require user permission before executing a tool.

    Args:
        tool_name: Name of the tool
        get_description: Function that takes tool args and returns a description string
        get_pattern: Optional function that takes tool args and returns a pattern string

    Example:
        @require_permission('run_shell',
                          get_description=lambda cmd: f"   {cmd}",
                          get_pattern=lambda cmd: cmd.split()[0] if cmd else None)
        def run_shell(command: str):
            ...
    """

    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            # Get the permission manager from environment/global state
            # Import here to avoid circular dependency
            from pathlib import Path

            try:
                # Get patchpal directory (same logic as in tools.py and cli.py)
                repo_root = Path(".").resolve()
                home = Path.home()
                patchpal_root = home / ".patchpal" / "repos"
                repo_name = repo_root.name
                repo_dir = patchpal_root / repo_name
                repo_dir.mkdir(parents=True, exist_ok=True)

                manager = PermissionManager(repo_dir)

                # Get description and pattern
                # First arg is usually 'self', but for @tool decorated functions it's the actual arg
                tool_args = args
                description = get_description(*tool_args, **kwargs)
                pattern = get_pattern(*tool_args, **kwargs) if get_pattern else None

                # Request permission
                if not manager.request_permission(tool_name, description, pattern):
                    return "Operation cancelled by user."

            except Exception as e:
                # If permission check fails, print warning but continue
                print(f"Warning: Permission check failed: {e}")

            # Execute the tool
            return func(*args, **kwargs)

        return wrapper

    return decorator
