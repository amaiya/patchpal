"""Shell command execution tools."""

import platform
import re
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


def _command_name(tokens: List[str]) -> str:
    """Name of the command in tokens, for grants: "grep", or "sed -n" if a flag follows.

    The flag lets multi-word grants such as "sed -n" match.
    """
    name = tokens[0].split("/")[-1]
    if len(tokens) > 1 and tokens[1].startswith("-"):
        name = f"{name} {tokens[1]}"
    return name.lower()


def _xargs_command(tokens: List[str]) -> Optional[str]:
    """The command xargs runs ("echo" if none), or None if this isn't xargs.

    Examples:
        >>> _xargs_command("xargs -0 rm -rf".split())
        'rm -rf'
    """
    if tokens[0] != "xargs":
        return None
    for i in range(1, len(tokens)):
        if not tokens[i].startswith("-"):
            return _command_name(tokens[i:])
    return "echo"  # xargs without a command runs echo


# Text that runs another command inside a command line ($(...), `...`, <(...), >(...)).
# A part containing one is never auto-approved by a command pattern.
_SUBSTITUTION_MARKERS = ("$(", "`", "<(", ">(")

# Shells whose -c argument is itself a command line
_SHELL_WRAPPERS = ("sh", "bash", "zsh", "ksh", "dash")
_POWERSHELL_PREFIXES = ("powershell -command", "pwsh -command", "powershell -c", "pwsh -c")

# find actions that run a command, and actions that delete or write files
_FIND_EXEC_ACTIONS = {"-exec", "-execdir", "-ok", "-okdir"}
_FIND_EXEC_END = {";", "\\;", "';'", '";"', "+"}
_FIND_WRITE_ACTIONS = {"-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}

# awk runs commands with system(), "cmd" | getline and print | "cmd", writes files with
# print > "file", and -f/-E/-i/-l run code that isn't on the command line
_AWK_NAMES = {"awk", "gawk", "mawk", "nawk"}
_AWK_RISKY_TEXT = ("system", "getline", "|", ">")
_AWK_RISKY_FLAGS = ("-f", "-E", "-i", "-l", "--file", "--exec", "--include", "--load")

# Redirect targets that don't write a file
_HARMLESS_REDIRECT_TARGETS = {"/dev/null", "/dev/stdout", "/dev/stderr", "nul"}

_REDIRECT = re.compile(r">+\|?(&?)\s*([^\s<>]*)")

# A shell variable assignment: VAR=value
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


def _unquoted(segment: str) -> str:
    """The segment with quoted and escaped text replaced by "_".

    POSIX quoting; on Windows only double quotes (cmd.exe). With unbalanced quotes the
    segment is returned as is, so nothing is hidden.
    """
    posix = platform.system() != "Windows"
    out: List[str] = []
    quote: Optional[str] = None
    i = 0
    while i < len(segment):
        ch = segment[i]
        if quote:
            if ch == quote:
                quote = None
                out.append("_")
            elif posix and quote == '"' and ch == "\\":
                i += 1
        elif posix and ch == "\\":
            out.append("_")
            i += 1
        elif ch == '"' or (posix and ch == "'"):
            quote = ch
        else:
            out.append(ch)
        i += 1
    return segment if quote else "".join(out)


def _writes_file(segment: str) -> bool:
    """True if the segment redirects output to a file (> f, >> f, &> f, 2> f, >| f).

    Redirects to another stream (2>&1, >&2) or to /dev/null are fine.
    """
    for dup, target in _REDIRECT.findall(_unquoted(segment)):
        if dup and (target.isdigit() or target == "-"):
            continue  # >&2, 2>&1, >&-
        if target.lower() in _HARMLESS_REDIRECT_TARGETS:
            continue
        return True
    return False


def _awk_runs_or_writes(tokens: List[str], segment: str) -> bool:
    """True if an awk command can run commands or write files.

    Errs toward asking: a comparison such as $1 > 5 also counts.
    """
    if tokens[0].split("/")[-1].lower() not in _AWK_NAMES:
        return False
    if any(token.startswith(_AWK_RISKY_FLAGS) for token in tokens[1:]):
        return True
    lower = segment.lower()
    return any(text in lower for text in _AWK_RISKY_TEXT)


def _is_vouchable(segment: str, tokens: List[str]) -> bool:
    """False if no grant for the command's name can vouch for the segment.

    That's when it runs a command substitution ($(...), backticks, <(...)), writes a
    file through a redirect, or is an awk program that can run commands or write files.
    """
    if any(marker in segment for marker in _SUBSTITUTION_MARKERS):
        return False
    return not (_writes_file(segment) or _awk_runs_or_writes(tokens, segment))


def _find_parts(
    segment: str, tokens: List[str], working_dir: Optional[str], vouchable: bool
) -> List["ShellPart"]:
    """Parts of a find command: one for every command it runs (-exec, -execdir, -ok,
    -okdir), and find itself unless it only runs them. find never gets a grant's
    approval if it deletes or writes files (-delete, -fprint, -fls ...).

    Examples:
        >>> [p.name for p in _find_parts("", "find . -exec grep -q x {} ; -exec rm {} ;".split(), None, True)]
        ['grep -q', 'rm']
    """
    parts: List[ShellPart] = []
    i = 1
    while i < len(tokens):
        if tokens[i].lower() in _FIND_EXEC_ACTIONS:
            end = i + 1
            while end < len(tokens) and tokens[end] not in _FIND_EXEC_END:
                end += 1
            run = tokens[i + 1 : end]
            if run:
                parts.append(ShellPart(_command_name(run), " ".join(run), working_dir, vouchable))
            i = end
        i += 1

    writes = any(token.lower() in _FIND_WRITE_ACTIONS for token in tokens)
    if writes or not parts:
        parts.insert(0, ShellPart("find", segment, working_dir, vouchable and not writes))
    return parts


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
        auto_grantable: False if no grant can vouch for the command, which is then
            asked about every time: it runs a command substitution ($(...), backticks,
            <(...)), redirects output to a file, is an awk program that can run
            commands or write files, is a find that deletes or writes files, or
            wrappers nest too deeply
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

        # Check the command after leading VAR=value assignments and time. An
        # assignment can change what the command runs (PATH=./bin ls runs ./bin/ls),
        # so no grant can vouch for it.
        assigns = False
        i = 0
        while i < len(tokens):
            if _ASSIGNMENT.match(tokens[i]):
                assigns = True
            elif tokens[i] == "time":
                if i + 1 < len(tokens) and tokens[i + 1] == "-p":
                    i += 1
            else:
                break
            i += 1
        if i == len(tokens):
            # Only assignments (PATH=./bin also applies to the commands after it) or time
            vouchable = not assigns and _is_vouchable(segment, tokens)
            parts.append(ShellPart(tokens[0].lower(), segment, working_dir, vouchable))
            continue
        if i:
            tokens = tokens[i:]
            segment = " ".join(tokens)
        auto_grantable = not assigns and _is_vouchable(segment, tokens)
        if tokens[0].startswith("-"):
            # Not a command: a piece of one split where the shell wouldn't (e.g. at an
            # escaped ; on Windows), so no grant for its "name" can vouch for it
            auto_grantable = False

        if tokens[0] in ("cd", "pushd", "popd") and auto_grantable:
            if tokens[0] == "cd" and len(tokens) > 1:
                working_dir = tokens[1]
            continue

        inner = _unwrap_shell_command(segment)
        if inner and _depth < 3:
            parts.extend(parse_shell_command(inner, _depth + 1, working_dir))
            if not auto_grantable:  # e.g. sh -c "..." > file
                parts.append(ShellPart(tokens[0].lower(), segment, working_dir, False))
            continue
        if inner:
            auto_grantable = False  # wrappers nested too deeply

        if tokens[0] == "find":
            parts.extend(_find_parts(segment, tokens, working_dir, auto_grantable))
            continue

        name = _xargs_command(tokens) or tokens[0].lower()
        parts.append(ShellPart(name, segment, working_dir, auto_grantable))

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
