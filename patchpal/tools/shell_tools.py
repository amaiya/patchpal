"""Shell command execution tools."""

import platform
import subprocess
from typing import List, NamedTuple, Optional

from patchpal.config import config
from patchpal.tools import common
from patchpal.tools.common import (
    DANGEROUS_PATTERNS,
    DANGEROUS_TOKENS,
    OutputFilter,
    _get_permission_manager,
    _operation_limiter,
)


def _extract_command_from_exec_wrapper(command_part: str) -> Optional[str]:
    """Extract the actual command from execution wrappers like find -exec, xargs.

    These wrappers are security-sensitive because they can bypass the harmless
    command list by delegating to another command.

    Args:
        command_part: A single command string (not compound)

    Returns:
        The extracted command if wrapper detected, None otherwise

    Examples:
        >>> _extract_command_from_exec_wrapper("find . -exec grep -l pattern {} \\;")
        'grep -l'
        >>> _extract_command_from_exec_wrapper("xargs rm -rf")
        'rm'
        >>> _extract_command_from_exec_wrapper("ls -la")
        None
    """
    cmd_lower = command_part.strip().lower()

    # find with -exec or -execdir: extract the command after -exec/-execdir
    if cmd_lower.startswith("find "):
        for exec_flag in ["-exec", "-execdir"]:
            if exec_flag in cmd_lower:
                # Find the position of -exec/-execdir
                parts = command_part.split()
                try:
                    exec_idx = next(i for i, p in enumerate(parts) if p.lower() == exec_flag)
                    if exec_idx + 1 < len(parts):
                        # Extract the command and possibly the first flag (e.g., 'sed -n')
                        executed_cmd = parts[exec_idx + 1]
                        # Strip common path prefixes and get just the command name
                        if "/" in executed_cmd:
                            executed_cmd = executed_cmd.split("/")[-1]

                        # Check if there's a flag right after the command (e.g., sed -n)
                        # This allows matching multi-word patterns like 'sed -n' in harmless list
                        if exec_idx + 2 < len(parts) and parts[exec_idx + 2].startswith("-"):
                            # Include the flag for patterns like 'sed -n'
                            executed_cmd = f"{executed_cmd} {parts[exec_idx + 2]}"

                        return executed_cmd
                except StopIteration:
                    pass

    # xargs: extract the command being executed
    if cmd_lower.startswith("xargs "):
        # xargs runs a command on each line of input
        # The command comes after xargs and its options
        parts = command_part.split()
        # Skip 'xargs' and any options (start with -)
        for i in range(1, len(parts)):
            if not parts[i].startswith("-"):
                executed_cmd = parts[i]
                if "/" in executed_cmd:
                    executed_cmd = executed_cmd.split("/")[-1]

                # Check if there's a flag right after the command (e.g., sed -n)
                if i + 1 < len(parts) and parts[i + 1].startswith("-"):
                    executed_cmd = f"{executed_cmd} {parts[i + 1]}"

                return executed_cmd
        # If no command specified, xargs defaults to 'echo' (safe)
        return "echo"

    return None


# Text that runs another command inside a command line ($(...), `...`, <(...), >(...)).
# A part containing one is never auto-approved by a command pattern.
_SUBSTITUTION_MARKERS = ("$(", "`", "<(", ">(")

# Shells whose -c argument is itself a command line
_SHELL_WRAPPERS = ("sh", "bash", "zsh", "ksh", "dash")
_POWERSHELL_PREFIXES = ("powershell -command", "pwsh -command", "powershell -c", "pwsh -c")


def _split_shell_segments(cmd: str, honor_quotes: Optional[bool] = None) -> List[str]:
    """Split a command line into simple commands on &&, ||, ;, &, |, |& and newlines.

    Redirections such as 2>&1, >&2 and &> are not separators.

    With honor_quotes (the default except on Windows), separators inside quotes don't
    split and backslash escapes are honoured, as in POSIX shells. On Windows (cmd.exe
    has different quoting rules), or if the quotes are unbalanced, every separator
    splits: this may split more than the shell does, but never hides a command.

    Examples:
        >>> _split_shell_segments("pytest -q 2>&1 | tail -1; git add x && git commit")
        ['pytest -q 2>&1 ', ' tail -1', ' git add x ', ' git commit']
    """
    if honor_quotes is None:
        honor_quotes = platform.system() != "Windows"

    segments: List[str] = []
    buf: List[str] = []
    quote: Optional[str] = None
    i, n = 0, len(cmd)

    def end_segment():
        segments.append("".join(buf))
        buf.clear()

    while i < n:
        ch = cmd[i]
        if honor_quotes:
            if quote == "'":
                buf.append(ch)
                if ch == "'":
                    quote = None
                i += 1
                continue
            if ch == "\\" and i + 1 < n:
                buf.append(cmd[i : i + 2])
                i += 2
                continue
            if quote == '"':
                buf.append(ch)
                if ch == '"':
                    quote = None
                i += 1
                continue
            if ch in ("'", '"'):
                quote = ch
                buf.append(ch)
                i += 1
                continue

        nxt = cmd[i + 1] if i + 1 < n else ""
        if ch in (";", "\n", "\r"):
            end_segment()
            i += 1
        elif ch == "|":
            end_segment()
            i += 2 if nxt in ("|", "&") else 1  # ||, |&
        elif ch == "&":
            prev = cmd[i - 1] if i > 0 else ""
            if prev in ("<", ">") or nxt == ">":  # 2>&1, <&3, &> file
                buf.append(ch)
                i += 1
            else:
                end_segment()
                i += 2 if nxt == "&" else 1  # &&, &
        else:
            buf.append(ch)
            i += 1

    if quote is not None:
        # Unbalanced quotes: split on every separator instead
        return _split_shell_segments(cmd, honor_quotes=False)

    end_segment()
    return segments


def _unwrap_shell_command(segment: str) -> Optional[str]:
    """Return the command line that a wrapper runs (sh -c "...", eval ..., pwsh -c "..."), else None."""
    lower = segment.lower()
    prefixes = [f"{w} -c" for w in _SHELL_WRAPPERS] + list(_POWERSHELL_PREFIXES) + ["eval"]
    for prefix in prefixes:
        if lower == prefix or lower.startswith(prefix + " "):
            inner = segment[len(prefix) :].strip()
            if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in ("'", '"'):
                inner = inner[1:-1]
            return inner
    return None


class ShellPart(NamedTuple):
    """One command of a shell command line, as checked for permission.

    Attributes:
        name: Command name for grants, lowercase (e.g. "git"; for find -exec and
            xargs, the command they run, e.g. "grep -l")
        command: The command's text (e.g. "git status --short"), for multi-word grants
        working_dir: Directory set by a preceding cd, if any
        auto_grantable: False if the command runs a command substitution ($(...),
            backticks, <(...)) or wrappers nest too deeply: no grant can vouch for it
    """

    name: str
    command: str
    working_dir: Optional[str] = None
    auto_grantable: bool = True

    @property
    def pattern(self) -> str:
        """Grant pattern: "name@directory" after a cd, else "name" (@, not :, for C:\\ paths)."""
        return f"{self.name}@{self.working_dir}" if self.working_dir else self.name


def parse_shell_command(
    cmd: str, _depth: int = 0, _working_dir: Optional[str] = None
) -> List[ShellPart]:
    """Break a command line into the commands that each need permission.

    Every command in a chain or pipeline (&&, ||, ;, &, |, newlines) is a part, and so
    is every command run by sh -c, bash -c, eval or powershell -Command. cd, pushd and
    popd only set the directory of the parts after them, unless they are the only command.

    Examples:
        >>> [p.pattern for p in parse_shell_command("cd /tmp && python x.py | grep y")]
        ['python@/tmp', 'grep@/tmp']
        >>> [p.name for p in parse_shell_command("find . -exec grep -l x {} +; xargs rm")]
        ['grep -l', 'rm']
    """
    parts: List[ShellPart] = []
    working_dir = _working_dir
    segments = [s.strip() for s in _split_shell_segments(cmd) if s.strip()]

    for segment in segments:
        tokens = segment.split()
        auto_grantable = not any(marker in segment for marker in _SUBSTITUTION_MARKERS)

        if tokens[0] in ("cd", "pushd", "popd") and auto_grantable:
            if tokens[0] == "cd" and len(tokens) > 1:
                working_dir = tokens[1]
            continue

        inner = _unwrap_shell_command(segment)
        if inner and _depth < 3:
            parts.extend(parse_shell_command(inner, _depth + 1, working_dir))
            continue
        if inner:
            auto_grantable = False  # wrappers nested too deeply

        name = _extract_command_from_exec_wrapper(segment) or tokens[0]
        parts.append(ShellPart(name.lower(), segment, working_dir, auto_grantable))

    if not parts and segments:
        # Only cd/pushd/popd: the command is the directory change itself
        parts.append(ShellPart(segments[0].split()[0].lower(), segments[0], working_dir))

    return parts


def run_shell(cmd: str) -> str:
    """
    Run a safe shell command in the repository.

    Args:
        cmd: The shell command to execute

    Returns:
        Combined stdout and stderr output

    Raises:
        ValueError: If command contains forbidden operations
    """
    # Every command in a chain, pipeline or sh -c must be approved on its own
    if not _get_permission_manager().request_shell_permission(cmd, parse_shell_command(cmd)):
        return "Operation cancelled by user."

    _operation_limiter.check_limit(f"run_shell({cmd[:50]}...)")

    # Check for dangerous tokens (privilege escalation commands)
    # Token-based matching: splits command and checks each token
    if any(tok in DANGEROUS_TOKENS for tok in cmd.split()):
        error_msg = (
            f"Blocked dangerous command: {cmd}\nForbidden operations: {', '.join(DANGEROUS_TOKENS)}"
        )
        # Log blocked command
        try:
            from patchpal.tools.audit import log_action_blocked

            log_action_blocked(
                tool_name="run_shell",
                description=f"Shell command: {cmd[:100]}",
                reason="dangerous_command",
                pattern=next((tok for tok in cmd.split() if tok in DANGEROUS_TOKENS), None),
            )
        except Exception:
            pass  # Don't fail if audit logging fails
        raise ValueError(error_msg)

    # Check for dangerous patterns (destructive operations)
    # Substring matching: checks if pattern appears anywhere in command
    for pattern in DANGEROUS_PATTERNS:
        if pattern in cmd:
            error_msg = f"Blocked dangerous pattern in command: {pattern}\nFull command: {cmd}"
            # Log blocked command
            try:
                from patchpal.tools.audit import log_action_blocked

                log_action_blocked(
                    tool_name="run_shell",
                    description=f"Shell command: {cmd[:100]}",
                    reason="dangerous_pattern",
                    pattern=pattern,
                )
            except Exception:
                pass  # Don't fail if audit logging fails
            raise ValueError(error_msg)

    result = subprocess.run(
        cmd,
        shell=True,
        capture_output=True,
        cwd=common.REPO_ROOT,
        timeout=config.SHELL_TIMEOUT,
    )

    # Decode output with error handling for problematic characters
    # Use utf-8 on all platforms with 'replace' to handle encoding issues
    stdout = result.stdout.decode("utf-8", errors="replace") if result.stdout else ""
    stderr = result.stderr.decode("utf-8", errors="replace") if result.stderr else ""

    output = stdout + stderr

    # Apply output filtering to reduce token usage
    if OutputFilter.should_filter(cmd):
        filtered_output = OutputFilter.filter_output(cmd, output)
        # Log if we filtered significantly (>50% reduction)
        original_lines = len(output.split("\n"))
        filtered_lines = len(filtered_output.split("\n"))
        if filtered_lines < original_lines * 0.5:
            try:
                from patchpal.tools.audit import log_action_result

                reduction_pct = int((1 - filtered_lines / original_lines) * 100)
                log_action_result(
                    tool_name="output_filter",
                    description=f"Filtered shell output: {original_lines} → {filtered_lines} lines ({reduction_pct}% reduction)",
                    success=True,
                    context={
                        "command": cmd[:100],
                        "original_lines": original_lines,
                        "filtered_lines": filtered_lines,
                    },
                )
            except Exception:
                pass  # Don't fail if audit logging fails
        return filtered_output

    return output
