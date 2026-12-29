"""Find files tool for searching files by glob pattern.

This tool provides fast file searching using glob patterns, similar to fd.
Useful for read-only agents that need to explore the repository structure
without requiring run_shell access.
"""

import fnmatch
import os
from pathlib import Path
from typing import Optional

from patchpal.tools.common import (
    REPO_ROOT,
    _operation_limiter,
    depth_limited_walk,
    require_permission_for_read,
)

MAX_RESULTS = 100
MAX_OUTPUT_BYTES = 50 * 1024

# Searched only when a pattern names it exactly (see _walk_pattern)
GIT_DIR = ".git"


def _split_glob(pattern: str) -> tuple[list[str], bool]:
    """Split a glob into path segments, normalized the way Path.glob() reads it.

    Backslashes become separators, empty segments ("a//b") and "." segments
    ("./a") are dropped, and a trailing slash is reported separately because
    it restricts the match to directories.
    """
    pattern = pattern.replace("\\", "/")
    dir_only = pattern.endswith("/")
    segments = [seg for seg in pattern.split("/") if seg not in ("", ".")]
    return segments, dir_only


def _reject_absolute_pattern(pattern: str) -> None:
    """Raise ValueError for patterns that would leave the search directory.

    A leading slash (including UNC paths like //server/share) would otherwise
    be dropped silently by _split_glob(). On Windows, os.path.join() restarts
    at any segment with a drive letter ("C:"), so such a segment anywhere in
    the pattern would move the search outside the search directory.
    """
    normalized = pattern.replace("\\", "/")
    if normalized.startswith("/") or any(
        os.path.splitdrive(seg)[0] for seg in normalized.split("/")
    ):
        raise ValueError(
            f"Absolute patterns are not supported: {pattern!r}. "
            "Use the 'path' argument to choose the search directory."
        )


def _segments_match(path_parts: tuple[str, ...], pattern_parts: list[str]) -> bool:
    """Match path segments against pattern segments, anchored at the start.

    A "**" segment matches zero or more path segments, anywhere in the
    pattern. Every other segment is matched with fnmatch.
    """
    # reachable[j] is True when the pattern segments so far can match path_parts[:j]
    reachable = [True] + [False] * len(path_parts)
    for seg in pattern_parts:
        if seg == "**":
            for j in range(1, len(path_parts) + 1):
                reachable[j] = reachable[j] or reachable[j - 1]
        else:
            nxt = [False] * (len(path_parts) + 1)
            for j in range(1, len(path_parts) + 1):
                nxt[j] = reachable[j - 1] and fnmatch.fnmatchcase(path_parts[j - 1], seg)
            reachable = nxt
    return reachable[len(path_parts)]


def _matches_glob_pattern(file_path: Path, search_dir: Path, pattern: str) -> bool:
    """Check if a file matches a glob pattern.

    The pattern is anchored at search_dir, like Path.glob(), so "sub/*" only
    matches files directly inside search_dir/sub. "**" matches zero or more
    directories anywhere in the pattern, so "**/*.py" includes top level
    files and "src/**/test_*.py" includes src/test_root.py. Works the same on
    Python 3.10 and later, without pathlib's full_match().

    Args:
        file_path: Absolute path to the file
        search_dir: Base search directory
        pattern: Glob pattern (e.g., '*.py', '**/*.js', 'src/*.txt')

    Returns:
        True if file matches the pattern
    """
    try:
        rel_path = file_path.relative_to(search_dir)
    except ValueError:
        return False

    segments, dir_only = _split_glob(pattern)
    if dir_only:
        # A trailing slash selects directories, and find() only returns files
        return False

    # Match against relative path for patterns with directory structure
    if "**" in pattern or "/" in pattern or "\\" in pattern:
        return _segments_match(rel_path.parts, segments)
    else:
        # Match against just the filename for simple patterns
        return fnmatch.fnmatchcase(file_path.name, pattern)


def _is_literal(segment: str) -> bool:
    """True if a pattern segment names one entry exactly (no wildcards)."""
    return segment != "**" and not any(ch in segment for ch in "*?[")


def _scan(directory: str) -> list[os.DirEntry[str]]:
    """List a directory, returning an empty list if it cannot be read."""
    try:
        with os.scandir(directory) as it:
            return list(it)
    except OSError:
        return []


def _is_dir(entry: os.DirEntry[str]) -> bool:
    try:
        return bool(entry.is_dir())  # follows symlinks, like Path.glob()
    except OSError:
        return False


def _is_real_dir(entry: os.DirEntry[str]) -> bool:
    try:
        # "**" does not descend into symlinked folders, like Path.glob()
        return bool(entry.is_dir(follow_symlinks=False))
    except OSError:
        return False


def _is_file(entry: os.DirEntry[str]) -> bool:
    try:
        return bool(entry.is_file())  # follows symlinks, like Path.is_file()
    except OSError:
        return False


def _walk_pattern(directory: str, segments: list[str], out: list[str]) -> None:
    """Collect files that the pattern segments select below directory.

    Symlink behavior follows Path.glob(): a folder reached through a literal
    or wildcard segment is entered even when it is a symlink, while "**"
    only descends into real folders. Because "**" never follows symlinks and
    every other segment consumes one pattern segment, symlink loops end.
    Unlike Path.glob() on Python 3.12 and earlier, a trailing "**" also
    collects files, so results do not depend on the Python version.
    The walk applies the same segment rules as _segments_match(), so its
    files need no second matching pass.

    Each "**" followed by more segments starts a walk of the remaining
    pattern from every folder below it, so patterns with several "**"
    (like "**/a/**/b/**/c") can be slow on very large trees.

    ".git" is only entered (or listed, when it is a file, as in submodules
    and worktrees) if a segment names it exactly, as in ".git/config". "**"
    and wildcards skip it: it is rarely in .gitignore, and its internals
    would otherwise fill most results of a search like "**/*".
    """
    if not segments:
        return
    seg = segments[0]
    rest = segments[1:]
    if seg == "**":
        while rest and rest[0] == "**":
            rest = rest[1:]
        stack = [directory]
        while stack:
            current = stack.pop()
            if rest:
                _walk_pattern(current, rest, out)
            else:
                # Trailing "**" selects every file below, at any depth
                for entry in _scan(current):
                    if entry.name == GIT_DIR:
                        continue
                    if _is_real_dir(entry):
                        stack.append(entry.path)
                    elif _is_file(entry):
                        out.append(entry.path)
                continue
            for entry in _scan(current):
                if entry.name != GIT_DIR and _is_real_dir(entry):
                    stack.append(entry.path)
        return
    trailing_stars = bool(rest) and all(part == "**" for part in rest)
    for entry in _scan(directory):
        if entry.name == GIT_DIR and seg != GIT_DIR:
            continue
        if not fnmatch.fnmatchcase(entry.name, seg):
            continue
        child = entry.path
        if not rest or trailing_stars:
            if _is_file(entry):
                out.append(child)
        if rest and _is_dir(entry):
            _walk_pattern(child, rest, out)


def _has_entry(directory: str, name: str) -> bool:
    """True if directory holds an entry named exactly name, case included.

    os.path.isdir() and isfile() ignore case on Windows and macOS, which
    would let "Src/*.py" match src/ (and print it as "Src/...") while
    fnmatchcase() and the depth limited search would not.
    """
    try:
        return name in os.listdir(directory)
    except OSError:
        return False


def _unlimited_matches(search_dir: Path, pattern: str) -> list[Path]:
    """Return files matching an unlimited pattern, starting at the longest
    literal prefix so unrelated folders are not walked."""
    segments, dir_only = _split_glob(pattern)
    if dir_only:
        # A trailing slash selects directories, and find() only returns files
        return []
    if not ("**" in pattern or "/" in pattern or "\\" in pattern):
        # Simple filename pattern: search recursively, like base glob("**/pattern")
        segments = ["**"] + segments
    if not segments:
        return []
    start = str(search_dir)
    index = 0
    while index < len(segments) and _is_literal(segments[index]) and segments[index] != "..":
        if not _has_entry(start, segments[index]):
            return []
        start = os.path.join(start, segments[index])
        index += 1
    rest = segments[index:]
    out: list[str] = []
    if not rest:
        # The pattern names one file exactly
        if os.path.isfile(start):
            out.append(start)
        return [Path(p) for p in out]
    if index and not os.path.isdir(start):
        return []
    _walk_pattern(start, rest, out)
    return [Path(p) for p in dict.fromkeys(out)]


@require_permission_for_read(
    "find",
    get_description=lambda pattern="**/*", path=None, max_depth=None: (
        f"   Search for files matching '{pattern}'" + (f" in {path}" if path else "")
    ),
    get_pattern=lambda pattern="**/*", path=None, max_depth=None: path,
)
def find(pattern: str = "**/*", path: Optional[str] = None, max_depth: Optional[int] = None) -> str:
    """Search for files by glob pattern.

    Returns matching file paths relative to the search directory, sorted by
    modification time (most recent first). Respects .gitignore patterns.

    Args:
        pattern: Glob pattern to match files (default: "**/*" for all files).
                 Examples: '*.py', '**/*.json', 'src/**/*.spec.ts'
        path: Directory to search in (default: repository root). Can be relative to repo root or absolute.
        max_depth: Maximum directory depth to traverse (default: None for unlimited).
                   Example: max_depth=2 searches up to 2 levels deep from the search directory.

    Returns:
        Newline-separated list of matching file paths, sorted by modification time
    """
    _operation_limiter.check_limit(f"find({pattern})")
    _reject_absolute_pattern(pattern)

    # Determine search directory
    if path:
        expanded_path = os.path.expanduser(path)
        path_obj = Path(expanded_path)
        if path_obj.is_absolute():
            search_dir = path_obj.resolve()
        else:
            search_dir = (REPO_ROOT / expanded_path).resolve()

        if not search_dir.exists():
            raise ValueError(f"Path not found: {path}")

        if not search_dir.is_dir():
            raise ValueError(f"Path is not a directory: {path}")
    else:
        search_dir = REPO_ROOT

    # Collect candidate files
    if max_depth is not None:
        # Depth-limited: walk tree and filter by pattern
        all_files = [p for p in depth_limited_walk(search_dir, max_depth) if p.is_file()]
        matches = [f for f in all_files if _matches_glob_pattern(f, search_dir, pattern)]
    else:
        # Unlimited: walk only the folders the pattern can reach and apply the
        # same matching rules as the depth limited search, so both match the
        # same paths and results do not depend on the Python version
        # (Path.glob changed how a trailing "**" treats files in 3.13).
        # The two still differ on hidden folders: the depth limited walk
        # skips them, while this one enters them (as Path.glob does), except
        # .git, which is only entered when the pattern names it.
        matches = _unlimited_matches(search_dir, pattern)

    # Load gitignore patterns if .gitignore exists
    gitignore_patterns = _load_gitignore_patterns(REPO_ROOT)

    # Filter out gitignored files
    filtered_matches = []
    for match in matches:
        if not _is_gitignored(match, REPO_ROOT, gitignore_patterns):
            filtered_matches.append(match)

    matches = filtered_matches

    # Collect files with modification times
    files_with_mtime = []
    for file_path in matches:
        try:
            mtime = file_path.stat().st_mtime
            # Relativize path
            try:
                rel_path = file_path.relative_to(REPO_ROOT)
            except ValueError:
                # File is outside repo root
                rel_path = file_path.relative_to(search_dir)
            files_with_mtime.append((str(rel_path), mtime))
        except OSError:
            # Skip files we can't stat
            continue

    # Sort by modification time (most recent first)
    files_with_mtime.sort(key=lambda x: x[1], reverse=True)

    # Limit results
    truncated = len(files_with_mtime) > MAX_RESULTS
    files_with_mtime = files_with_mtime[:MAX_RESULTS]

    # Extract just the paths
    result_files = [f[0] for f in files_with_mtime]

    if not result_files:
        return "No files found matching pattern"

    result_text = "\n".join(result_files)

    if truncated:
        result_text += f"\n\n[{MAX_RESULTS} results limit reached; refine the pattern for more specific results]"

    # Truncate if output is too large
    if len(result_text.encode("utf-8")) > MAX_OUTPUT_BYTES:
        result_text = result_text[: MAX_OUTPUT_BYTES // 2] + "\n\n[output truncated]"

    return result_text


def _load_gitignore_patterns(repo_root: Path) -> list:
    """Load patterns from .gitignore file."""
    gitignore_path = repo_root / ".gitignore"
    patterns = []

    if not gitignore_path.exists():
        return patterns

    try:
        with open(gitignore_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                # Skip empty lines and comments
                if line and not line.startswith("#"):
                    patterns.append(line)
    except Exception:
        # If we can't read .gitignore, just continue without it
        pass

    return patterns


def _is_gitignored(file_path: Path, repo_root: Path, patterns: list) -> bool:
    """Check if a file matches any gitignore pattern."""
    if not patterns:
        return False

    try:
        rel_path = file_path.relative_to(repo_root)
    except ValueError:
        # File is outside repo root
        return False

    rel_path_str = str(rel_path)
    parts = rel_path.parts

    for pattern in patterns:
        # Skip negation patterns (we're doing simple matching)
        if pattern.startswith("!"):
            continue

        # Remove trailing slash
        pattern = pattern.rstrip("/")

        # Root-anchored patterns (e.g., "/site") match only from the repo root
        if pattern.startswith("/"):
            pattern = pattern.lstrip("/")
            for i in range(1, len(parts) + 1):
                if fnmatch.fnmatchcase("/".join(parts[:i]), pattern):
                    return True
            continue

        # Check for directory-only patterns
        if pattern.endswith("/"):
            pattern = pattern.rstrip("/")
            # Check if any parent directory matches
            for part in parts[:-1]:  # Exclude filename
                if _match_pattern(part, pattern):
                    return True
        else:
            # Match against full path or any path component
            if _match_pattern(rel_path_str, pattern):
                return True
            # Also check if pattern matches any directory name
            for part in parts:
                if _match_pattern(part, pattern):
                    return True

    return False


def _match_pattern(text: str, pattern: str) -> bool:
    """Simple glob pattern matching."""
    # Convert glob pattern to something we can match
    if "**" in pattern:
        # Recursive pattern
        pattern = pattern.replace("**", "*")

    if "*" in pattern:
        # Use Path.match for glob patterns
        return Path(text).match(pattern)
    else:
        # Exact match
        return text == pattern or text.endswith(f"/{pattern}")
