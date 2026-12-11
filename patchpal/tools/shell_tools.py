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

# Shell keywords before a command (if rm x; then ...) or closing a block (fi, done):
# the command after them is checked, and on their own they run nothing
_SHELL_KEYWORDS = {
    "if", "then", "elif", "else", "fi", "do", "done", "while", "until",
    "esac", "!", "{", "}", "(", ")",
}  # fmt: skip
# Keywords that end a block: only redirects of the whole block can follow them
_BLOCK_CLOSERS = {"fi", "done", "esac", "}", ")"}

# A redirect before the command (2>/dev/null rm x, <in cmd)
_REDIRECT_FIRST = re.compile(r"\d*[<>]")

# timeout's duration (600, 1.5, 10s, 2m) and its options that take a value
_TIMEOUT_DURATION = re.compile(r"\d+(\.\d+)?[smhd]?")
_TIMEOUT_VALUE_OPTIONS = {"--signal", "--kill-after"}


def _skip_timeout(tokens: List[str], i: int) -> Optional[int]:
    """Index of the command after "timeout [OPTIONS] DURATION" at tokens[i], or None
    if the arguments aren't clear (e.g. a duration that is a variable).

    Examples:
        >>> _skip_timeout("timeout -k 5 --preserve-status 600 pytest -q".split(), 0)
        5
    """
    i += 1
    while i < len(tokens) and tokens[i].startswith("-"):
        token = tokens[i]
        i += 1
        if token == "--":
            break
        if token in _TIMEOUT_VALUE_OPTIONS or (
            not token.startswith("--") and token[-1] in "sk"  # -s SIG, -k DUR, -vk DUR
        ):
            i += 1
    if i < len(tokens) and _TIMEOUT_DURATION.fullmatch(tokens[i]):
        return i + 1
    return None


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


def _value_open(text: str) -> bool:
    """True if text ends inside quotes or an unclosed (, as in S=$(mktemp -d or X="a."""
    quotes = "'\"" if platform.system() != "Windows" else '"'
    unquoted = _unquoted(text)
    if unquoted == text and any(q in text for q in quotes):
        return True  # Unbalanced quotes (_unquoted returns the text unchanged)
    return unquoted.count("(") > unquoted.count(")")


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


# Commands that can delete, move, or change a file named on their command line
_FILE_CHANGING_COMMANDS = {
    "rm", "mv", "cp", "truncate", "shred", "tee", "dd", "touch", "ln", "install",
    "rsync", "chmod", "chown", "del", "erase", "move", "copy", "ren", "rename",
}  # fmt: skip


def _modifies_audit_log(cmd: str) -> bool:
    """True if a command names audit.log and redirects output or uses a command
    that changes files (rm, mv, truncate, sed -i, ...). Reading it (tail, grep) is fine.

    This catches mistakes, not a determined agent: a command that never spells
    out "audit.log" (audit.lo?, a variable, rm -r ~/.patchpal) isn't caught. The
    file tools block writes to the log by its real path (see _check_not_audit_log).
    """
    if "audit.log" not in cmd:
        return False
    for segment in _split_shell_segments(cmd, honor_quotes=True):
        if "audit.log" not in segment:
            continue
        if _writes_file(segment):
            return True
        tokens = segment.split()
        names = {token.split("/")[-1].lower() for token in tokens}
        if names & _FILE_CHANGING_COMMANDS:
            return True
        if names & {"sed", "perl"} and any(token.startswith("-i") for token in tokens):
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
    file through a redirect, is an awk program that can run commands or write files,
    or names a sensitive file (.env, credentials, SSH keys).
    """
    if any(marker in segment for marker in _SUBSTITUTION_MARKERS):
        return False
    if _names_sensitive_file(tokens):
        return False
    return not (_writes_file(segment) or _awk_runs_or_writes(tokens, segment))


def _names_sensitive_file(tokens: List[str]) -> bool:
    """True if a token is a path to a sensitive file the file tools refuse to open
    (see SENSITIVE_PATTERNS), so even a read-only command such as cat asks first.

    Matches whole path components ("cat .env" and "head ~/.aws/credentials", but not
    "README.environment.md"), plus .env variants such as .env.staging. This catches
    the agent reading credentials by accident or in the open; a command that never
    spells out the name (cat .e*, a variable) isn't caught here.
    """
    for token in tokens:
        path = token.strip("'\"").replace("\\", "/").lower()
        if "=" in path and not path.startswith(("/", ".", "~")):
            path = path.split("=", 1)[1]  # --env-file=.env, KEY=.env
        if not path:
            continue
        name = path.rstrip("/").rsplit("/", 1)[-1]
        if name == ".env" or name.startswith(".env."):
            return True
        for pattern in common.SENSITIVE_PATTERNS:
            if path == pattern or path.endswith("/" + pattern) or name == pattern:
                return True
    return False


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


# A heredoc operator: <<WORD, <<-WORD, <<'WORD', <<"WORD" or <<\WORD, ending at a word break
_HEREDOC_OP = re.compile(
    r"<<(-?)[ \t]*(\\?[A-Za-z0-9_.-]+|'[^'\n]*'|\"[^\"\n]*\")(?=[\s;&|<>()]|$)"
)

# Characters after which a word starts (so a # there begins a comment)
_WORD_BREAKS = " \t\n\r;&|()<>"


class _Segment(NamedTuple):
    """One simple command of a command line, with the heredocs it reads.

    Attributes:
        text: The command's text (heredoc bodies are not part of it)
        heredoc: Bodies of the heredocs it reads, joined by newlines
        expands: True if a heredoc body runs command substitutions ($(...) or
            backticks), which the shell does when the delimiter is unquoted
    """

    text: str
    heredoc: str = ""
    expands: bool = False


def _split_segments(
    cmd: str, honor_quotes: Optional[bool] = None, heredocs: bool = True
) -> List[_Segment]:
    """Split a command line into simple commands; see _split_shell_segments.

    With honor_quotes, also follows POSIX comments (# to the end of the line, where
    quotes and separators don't count) and, with heredocs, heredocs: the body is input
    to the command, not commands, so it isn't split. A heredoc is only recognized
    outside (...), $[...], ${...} and backticks, where << can mean something else;
    if one isn't terminated, heredocs are ignored and every line splits. Both
    fallbacks may split more than the shell does, but never hide a command.
    """
    if honor_quotes is None:
        honor_quotes = platform.system() != "Windows"
    heredocs = heredocs and honor_quotes

    texts: List[str] = []
    bodies: List[str] = []
    expands: List[bool] = []
    buf: List[str] = []
    quote: Optional[str] = None
    comment = False
    word_start = True
    nesting: List[str] = []  # closers expected for (, $[, ${ and backticks
    pending: list = []  # heredocs on the current line: (delimiter, strip_tabs, quoted, segment)
    i, n = 0, len(cmd)

    def end_segment():
        texts.append("".join(buf))
        bodies.append("")
        expands.append(False)
        buf.clear()

    while i < n:
        ch = cmd[i]
        if comment and ch != "\n":
            i += 1  # Comments run to the end of the line and are ignored, quotes and all
            continue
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
                word_start = False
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
                word_start = False
                continue
            if ch == "#" and word_start:
                comment = True
                i += 1
                continue
            if heredocs and ch == "<" and cmd.startswith("<<<", i):
                buf.append("<<<")  # A here-string, not a heredoc
                i += 3
                word_start = False
                continue
            if heredocs and ch == "<" and not nesting and cmd.startswith("<<", i):
                match = _HEREDOC_OP.match(cmd, i)
                if match:
                    word = match.group(2)
                    quoted = word[0] in "'\"\\"
                    delimiter = word[1:-1] if word[0] in "'\"" else word.lstrip("\\")
                    pending.append((delimiter, match.group(1) == "-", quoted, len(texts)))
                    buf.append(match.group(0))
                    i = match.end()
                    word_start = False
                    continue
            # Track (...), $[...], ${...} and backticks, where << isn't a heredoc
            if ch == "`":
                if nesting and nesting[-1] == "`":
                    nesting.pop()
                else:
                    nesting.append("`")
            elif nesting and ch == nesting[-1]:
                nesting.pop()
            elif ch == "(":
                nesting.append(")")
            elif ch in "[{" and i > 0 and cmd[i - 1] == "$":
                nesting.append("]" if ch == "[" else "}")

        nxt = cmd[i + 1] if i + 1 < n else ""
        if ch == "\n":
            comment = False
            end_segment()
            i += 1
            # Heredoc bodies start on the next line, one after another
            for delimiter, strip_tabs, quoted, index in pending:
                lines: List[str] = []
                while True:
                    end = cmd.find("\n", i)
                    line = cmd[i:] if end == -1 else cmd[i:end]
                    if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                        i = n if end == -1 else end + 1
                        break
                    if end == -1:
                        # Not terminated: ignore heredocs, so every line is checked
                        return _split_segments(cmd, honor_quotes, heredocs=False)
                    lines.append(line)
                    i = end + 1
                body = "\n".join(lines)
                bodies[index] = f"{bodies[index]}\n{body}" if bodies[index] else body
                if not quoted and any(marker in body for marker in ("$(", "`")):
                    expands[index] = True
            pending = []
        elif ch in (";", "\r"):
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
        word_start = ch in _WORD_BREAKS

    if quote is not None:
        # Unbalanced quotes: split on every separator instead
        return _split_segments(cmd, honor_quotes=False)
    if pending:
        # A heredoc on the last line has no body: ignore heredocs
        return _split_segments(cmd, honor_quotes, heredocs=False)

    end_segment()
    return [_Segment(t, b, e) for t, b, e in zip(texts, bodies, expands)]


def _split_shell_segments(cmd: str, honor_quotes: Optional[bool] = None) -> List[str]:
    """Split a command line into simple commands on &&, ||, ;, &, |, |& and newlines.

    Redirections such as 2>&1, >&2 and &> are not separators.

    With honor_quotes (the default except on Windows), separators inside quotes don't
    split and backslash escapes are honoured, as in POSIX shells; # comments and
    heredoc bodies aren't split either (see _split_segments). On Windows (cmd.exe
    has different quoting rules), or if the quotes are unbalanced, every separator
    splits: this may split more than the shell does, but never hides a command.

    Examples:
        >>> _split_shell_segments("pytest -q 2>&1 | tail -1; git add x && git commit")
        ['pytest -q 2>&1 ', ' tail -1', ' git add x ', ' git commit']
    """
    return [segment.text for segment in _split_segments(cmd, honor_quotes)]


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
    segments = [s._replace(text=s.text.strip()) for s in _split_segments(cmd) if s.text.strip()]
    # A shell (sh, bash, ...) anywhere in the line may run heredoc text as commands
    # (bash <<EOF, cat <<EOF | sh, env bash <<EOF), so then the bodies are checked too
    runs_shell = any(
        token.split("/")[-1].lower() in _SHELL_WRAPPERS
        for s in segments
        for token in s.text.split()
    )
    # Index of the first part whose directory is unknown, after a cd in a subshell or block
    uncertain_from: Optional[int] = None

    for seg in segments:
        segment = seg.text
        tokens = segment.split()
        if seg.heredoc and runs_shell:
            if _depth < 3:
                parts.extend(parse_shell_command(seg.heredoc, _depth + 1, working_dir))
            else:
                parts.append(ShellPart(tokens[0].lower(), segment, working_dir, False))

        # Check the command after leading VAR=value assignments, time, timeout, and
        # shell keywords (if, then, do, !, {, ...). An assignment can change what the
        # command runs (PATH=./bin ls runs ./bin/ls), so no grant can vouch for it.
        all_tokens = list(tokens)
        assigns = timed = keywords = False
        i = 0
        while i < len(tokens):
            token = tokens[i]
            if _ASSIGNMENT.match(token):
                assigns = True
                # A value with spaces (S=$(mktemp -d x), X="a b") spans several tokens:
                # skip to its end, so its words aren't taken for the command
                while i + 1 < len(tokens) and _value_open(" ".join(tokens[: i + 1])):
                    i += 1
            elif token == "time":
                timed = True
                if i + 1 < len(tokens) and tokens[i + 1] == "-p":
                    i += 1
            elif token == "timeout":
                after = _skip_timeout(tokens, i)
                if after is None:
                    # Unclear arguments: what it runs is unknown, so no grant can vouch
                    assigns = True
                    break
                timed = True
                i = after
                continue
            elif token in _SHELL_KEYWORDS or (token.endswith("()") and len(token) > 2):
                keywords = True  # also f() of a function definition f() { ...; }
                if token in _BLOCK_CLOSERS:
                    # Only redirects of the whole block can follow (done < f, fi > out),
                    # checked below with the segment
                    i = len(tokens)
                    break
            elif token == "function":
                keywords = True
                i += 1  # and the function's name
            elif token in ("for", "select"):
                # for x in a b; do cmd (or for x do cmd): any command comes after "do"
                keywords = True
                rest = tokens[i + 1 :]
                i = i + 2 + rest.index("do") if "do" in rest else len(tokens)
                continue
            elif token == "case":
                # case WORD in: a pattern after it (*.py) rm x) is checked below
                keywords = True
                i += 3
                continue
            elif token.startswith("(") and not token.startswith("(("):
                # A subshell: (ls && rm x) -> check ls
                keywords = True
                tokens[i] = token.lstrip("(")
                continue
            else:
                break
            i += 1
        # A substitution in the skipped part still runs: for f in $(rm x) do ...
        prefix_runs = any(m in t for t in all_tokens[:i] for m in _SUBSTITUTION_MARKERS)
        if i >= len(tokens):
            if keywords and not assigns and not timed:
                # Only keywords (then, fi, done, a for header, ...) run nothing unless
                # they hold a substitution or redirect the block (done > out.txt)
                if _is_vouchable(segment, all_tokens) and not seg.expands:
                    continue
                parts.append(ShellPart(all_tokens[0].lower(), segment, working_dir, False))
                continue
            # Only assignments (PATH=./bin also applies to the commands after it) or time
            vouchable = not assigns and _is_vouchable(segment, tokens)
            parts.append(ShellPart(tokens[0].lower(), segment, working_dir, vouchable))
            continue
        if i:
            tokens = tokens[i:]
            segment = " ".join(tokens)
        auto_grantable = (
            not assigns and not prefix_runs and not seg.expands and _is_vouchable(segment, tokens)
        )
        if (
            tokens[0].startswith(("-", "("))
            or _REDIRECT_FIRST.match(tokens[0])
            or tokens[0].endswith(")")
        ):
            # Not a command name: a piece of one split where the shell wouldn't (e.g. at
            # an escaped ; on Windows), a redirect before the command (2>/dev/null rm x),
            # a case pattern (*.py) rm x), or nested subshells ((rm x) ), so no grant
            # for its "name" can vouch for it
            auto_grantable = False

        if tokens[0] in ("cd", "pushd", "popd") and auto_grantable:
            if keywords:
                # A cd in a subshell or after if/then/do may not apply to the commands
                # after it, so their directory is unknown: no grant can vouch for them
                if uncertain_from is None:
                    uncertain_from = len(parts)
            elif tokens[0] == "cd" and len(tokens) > 1:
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

    if uncertain_from is not None:
        parts[uncertain_from:] = [p._replace(auto_grantable=False) for p in parts[uncertain_from:]]

    dir_changes = [s.text for s in segments if s.text.split()[0] in ("cd", "pushd", "popd")]
    if not parts and dir_changes:
        # Only cd/pushd/popd: the command is the directory change itself
        parts.append(ShellPart(dir_changes[0].split()[0].lower(), dir_changes[0], working_dir))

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

    # Pass the full command so the audit log records it (shortened there only
    # if PATCHPAL_AUDIT_LOG_FULL isn't set)
    _operation_limiter.check_limit(f"run_shell({cmd})")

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

    if _modifies_audit_log(cmd):
        try:
            from patchpal.tools.audit import log_action_blocked

            log_action_blocked(
                tool_name="run_shell",
                description=f"Shell command: {cmd[:100]}",
                reason="audit_log",
            )
        except Exception:
            pass  # Don't fail if audit logging fails
        raise ValueError(f"Blocked command that modifies the audit log: {cmd}")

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
