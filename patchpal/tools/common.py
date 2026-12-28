"""Tools with security guardrails for safe code modification."""

import difflib
import importlib.util
import logging
import mimetypes
import os
import platform
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Optional

from urllib3.util.request import ACCEPT_ENCODING as _URLLIB3_ACCEPT_ENCODING

from patchpal.permissions import PermissionManager

try:
    from ddgs import DDGS  # noqa: F401
except ImportError:
    # Fall back to old package name if new one not installed
    pass

try:
    import pymupdf  # noqa: F401

    PYMUPDF_AVAILABLE = True
except ImportError:
    PYMUPDF_AVAILABLE = False

try:
    # Optional (Apache-2.0/BSD-3-Clause): PDFium bindings, used instead of pypdf if installed.
    # OSError: the wheel imported but its native PDFium library failed to load.
    import pypdfium2  # noqa: F401
    import pypdfium2.raw  # noqa: F401

    PYPDFIUM2_AVAILABLE = True
except (ImportError, OSError):
    PYPDFIUM2_AVAILABLE = False

# pypdf takes ~0.7s to import, so only check that it's installed here; it's imported
# where a PDF is read (extract_text_from_pdf here, _open_pdf in document_images).
PYPDF_AVAILABLE = importlib.util.find_spec("pypdf") is not None

try:
    import docx  # noqa: F401

    PYTHON_DOCX_AVAILABLE = True
except ImportError:
    PYTHON_DOCX_AVAILABLE = False

try:
    import pptx  # noqa: F401

    PYTHON_PPTX_AVAILABLE = True
except ImportError:
    PYTHON_PPTX_AVAILABLE = False

# Import version for user agent
try:
    from patchpal import __version__
except ImportError:
    __version__ = "unknown"

REPO_ROOT = Path(".").resolve()


def depth_limited_walk(root_dir: Path, max_depth: int):
    """Walk directory tree up to max_depth without traversing deeper.

    This is a shared utility for tools that need depth-limited traversal
    to avoid performance issues in large codebases.

    Args:
        root_dir: Root directory to start traversal
        max_depth: Maximum depth to traverse (0 = only root_dir level)

    Yields:
        Path objects found within depth limit (both files and directories)
    """

    def _walk(current_dir: Path, current_depth: int):
        """Recursively walk directories up to max_depth."""
        if current_depth > max_depth:
            return

        try:
            for item in current_dir.iterdir():
                yield item
                # Only recurse if we haven't reached max depth and it's a directory
                if item.is_dir() and not any(part.startswith(".") for part in item.parts):
                    if current_depth < max_depth:  # Check before recursing
                        yield from _walk(item, current_depth + 1)
        except (PermissionError, OSError):
            # Skip directories we can't read
            pass

    yield from _walk(root_dir, 0)


# Import config for centralized environment variable access
from patchpal.config import config  # noqa: E402

# Platform-aware command blocking - minimal list since we have permission system
# Allow dangerous operations if explicitly enabled via environment variable
if config.ALLOW_SUDO:
    # Dangerous operations allowed - no command blocking
    DANGEROUS_TOKENS = set()
    DANGEROUS_PATTERNS = []
elif platform.system() == "Windows":
    # Windows privilege escalation commands (token-based matching)
    DANGEROUS_TOKENS = {"runas", "psexec"}  # Run as different user, SysInternals elevated execution
    # Windows dangerous patterns (substring matching)
    DANGEROUS_PATTERNS = [
        "> \\\\.\\",  # Writing to device objects (e.g., \\.\PhysicalDrive0)
        "| dd",  # Piping to dd
        "| shred",  # Piping to shred (secure delete)
        "mkfs.",  # Format filesystem
        ":(){",  # Fork bomb
    ]
else:
    # Unix/Linux/macOS privilege escalation commands (token-based matching)
    DANGEROUS_TOKENS = {"sudo", "su", "doas"}  # Privilege escalation (doas is sudo alternative)
    # Unix/Linux/macOS dangerous patterns (substring matching)
    DANGEROUS_PATTERNS = [
        # Block dangerous device writes (but allow safe ones like /dev/null, /dev/zero, /dev/random, /dev/urandom)
        "> /dev/sd",  # Block disk devices (sda, sdb, etc.)
        "> /dev/nvme",  # Block NVMe devices
        "> /dev/hd",  # Block IDE devices
        "> /dev/vd",  # Block virtual disk devices
        "> /dev/xvd",  # Block Xen virtual disk devices
        "> /dev/loop",  # Block loop devices
        "> /dev/dm-",  # Block device mapper devices
        "> /dev/md",  # Block RAID devices
        "> /dev/mem",  # Block memory access
        "> /dev/kmem",  # Block kernel memory
        "> /dev/port",  # Block port I/O
        "rm -rf /",  # Recursive delete from root
        "| dd",  # Piping to dd (disk destroyer)
        "| sudo ",  # Piping to sudo (bypass token check)
        "| shred",  # Piping to shred (secure delete)
        "mkfs.",  # Format filesystem (mkfs.ext4, mkfs.xfs, etc.)
        ":(){",  # Fork bomb signature
    ]

# Backward compatibility alias
FORBIDDEN = DANGEROUS_TOKENS

# Sensitive file patterns
SENSITIVE_PATTERNS = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    "credentials.json",
    "secrets.yaml",
    "secrets.yml",
    ".aws/credentials",
    ".ssh/id_rsa",
    ".ssh/id_ed25519",
    "config/master.key",
    "config/credentials.yml.enc",
    ".npmrc",
    ".pypirc",
    "keyring.cfg",
}

# Critical files that should have warnings
CRITICAL_FILES = {
    "package.json",
    "package-lock.json",
    "pyproject.toml",
    "setup.py",
    "requirements.txt",
    "Cargo.toml",
    "Cargo.lock",
    "Dockerfile",
    "docker-compose.yml",
    "Makefile",
    ".github/workflows",
}

# Configuration
# Note: All configuration is now read directly from config module (patchpal.config)
# This allows dynamic environment variable changes and simpler testing

# Web request configuration
# Use browser-like User-Agent to avoid bot blocking (e.g., GitHub redirects work with browser UA)
# Use standard browser UA instead of identifying as AI/bot to avoid blocking by sites like Reddit
WEB_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
WEB_HEADERS = {
    "User-Agent": WEB_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    # Only advertise encodings urllib3 can actually decode. Hard-coding "br" without the
    # brotli package installed makes servers (e.g., Cloudflare) send Brotli bytes that
    # requests can't decompress, so web_fetch returned garbage. urllib3 includes br/zstd
    # here only when their decoders are installed.
    "Accept-Encoding": _URLLIB3_ACCEPT_ENCODING,
    "DNT": "1",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

# Global flag for requiring permission on ALL operations (including reads)
# Set via CLI flag --require-permission-for-all
_REQUIRE_PERMISSION_FOR_ALL = False


def set_require_permission_for_all(enabled: bool):
    """Set the global flag for requiring permission on all operations.

    This is called by the CLI when --require-permission-for-all is used.

    Args:
        enabled: If True, require permission for all operations including reads
    """
    global _REQUIRE_PERMISSION_FOR_ALL
    _REQUIRE_PERMISSION_FOR_ALL = enabled


def get_require_permission_for_all() -> bool:
    """Check if permission is required for all operations.

    Returns:
        True if --require-permission-for-all mode is active
    """
    return _REQUIRE_PERMISSION_FOR_ALL


# Template for MEMORY.md file
MEMORY_TEMPLATE = """# Project Memory

This file persists across PatchPal sessions. Use it to store:

- **Project context**: What this project is and what it does
- **Important decisions**: Technical choices and why they were made
- **Key facts**: Deployment info, database details, API endpoints
- **Known issues**: Bugs to fix, technical debt, TODOs
- **Team conventions**: Code style preferences, workflow guidelines

The agent reads this file at session start to understand your project context.

---

"""

# Instructions files from other agents, loaded when MEMORY.md has no content
INSTRUCTIONS_FALLBACK_FILES = ("AGENTS.md", "CLAUDE.md")


# Create patchpal directory structure in home directory
# Format: ~/.patchpal/repos/<repo-name>/
def _get_patchpal_dir() -> Path:
    """Get the patchpal directory for this repository."""
    home = Path.home()
    patchpal_root = home / ".patchpal" / "repos"

    # Use repo name (last part of path) to create unique directory
    repo_name = REPO_ROOT.name
    repo_dir = patchpal_root / repo_name

    # Create directories if they don't exist
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "backups").mkdir(exist_ok=True)

    return repo_dir


def _ensure_memory_file() -> Path:
    """Return the MEMORY.md path to use (the file is not created).

    Priority order:
    1. Repo root: MEMORY.md (if it exists, use it)
    2. PatchPal dir: ~/.patchpal/repos/<repo-name>/MEMORY.md

    This allows users to keep MEMORY.md in the repository (e.g., for version control)
    while maintaining backward compatibility with the home directory location.

    Returns:
        Path to the MEMORY.md file (either repo root or patchpal dir)
    """
    repo_memory_path = REPO_ROOT / "MEMORY.md"
    if repo_memory_path.exists():
        return repo_memory_path

    return PATCHPAL_DIR / "MEMORY.md"


def _has_user_content(text: str) -> bool:
    """Return True if text has anything beyond the (possibly present) MEMORY_TEMPLATE.

    Whitespace is ignored, so a template with blank lines added or removed is still empty.
    """
    normalized = " ".join(text.split())
    template = " ".join(MEMORY_TEMPLATE.split())
    return bool(normalized.replace(template, "", 1).strip())


PATCHPAL_DIR = _get_patchpal_dir()
BACKUP_DIR = PATCHPAL_DIR / "backups"
AUDIT_LOG_FILE = PATCHPAL_DIR / "audit.log"
MEMORY_FILE = _ensure_memory_file()


def get_memory_info() -> dict:
    """Get memory file information for display to agent.

    Uses MEMORY.md (repo root, then ~/.patchpal/repos/<repo-name>/). If it has no
    user content, falls back to AGENTS.md, then CLAUDE.md, in the repo root.

    Returns:
        dict with keys:
        - path: Path to memory file
        - name: File name (e.g., "MEMORY.md" or "AGENTS.md")
        - exists: bool
        - is_in_repo: bool (True if in repository root)
        - has_content: bool (True if has user content beyond template)
        - content: str (file content if exists)
        - location_note: str (human-readable location description)
    """
    info = {
        "path": MEMORY_FILE,
        "name": MEMORY_FILE.name,
        "exists": MEMORY_FILE.exists(),
        "is_in_repo": False,
        "has_content": False,
        "content": "",
        "location_note": "",
    }

    # Check if in repo
    try:
        MEMORY_FILE.relative_to(REPO_ROOT)
        info["is_in_repo"] = True
        info["location_note"] = "in repository root"
    except ValueError:
        info["location_note"] = f"at {MEMORY_FILE}"

    # Read content (a missing file has no content and falls through to AGENTS.md/CLAUDE.md)
    if info["exists"]:
        try:
            info["content"] = MEMORY_FILE.read_text(encoding="utf-8")
            info["has_content"] = _has_user_content(info["content"])
        except Exception:
            pass

    # No MEMORY.md content: fall back to instructions files shared with other agents
    if not info["has_content"]:
        fallback = _find_instructions_file()
        if fallback is not None:
            try:
                content = fallback.read_text(encoding="utf-8")
            except Exception:
                content = ""
            if content.strip():
                info.update(
                    {
                        "path": fallback,
                        "name": fallback.name,
                        "exists": True,
                        "is_in_repo": True,
                        "has_content": True,
                        "content": content,
                        "location_note": "in repository root",
                    }
                )

    return info


def _find_instructions_file() -> Optional[Path]:
    """Return the first INSTRUCTIONS_FALLBACK_FILES file found in the repo root."""
    for name in INSTRUCTIONS_FALLBACK_FILES:
        path = REPO_ROOT / name
        if path.is_file():
            return path
    return None


# Permission manager
_permission_manager = None


def _get_permission_manager() -> PermissionManager:
    """Get or create the global permission manager."""
    global _permission_manager
    if _permission_manager is None:
        _permission_manager = PermissionManager(PATCHPAL_DIR)
    return _permission_manager


# Audit logging setup with rotation
audit_logger = logging.getLogger("patchpal.audit")
if config.AUDIT_LOG and not audit_logger.handlers:
    from logging.handlers import RotatingFileHandler

    audit_logger.setLevel(logging.INFO)
    # Rotate at 10MB, keep 3 backup files (30MB total max)
    # Use UTF-8 encoding explicitly to handle Unicode characters on Windows
    handler = RotatingFileHandler(
        AUDIT_LOG_FILE,
        maxBytes=10 * 1024 * 1024,  # 10MB
        backupCount=3,
        encoding="utf-8",  # Explicitly use UTF-8 to avoid Windows cp1252 encoding issues
    )
    handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
    audit_logger.addHandler(handler)


# Operation counter for resource limits
class OperationLimiter:
    """Track operations to prevent abuse."""

    def __init__(self):
        self.operations = 0
        self.max_operations = config.MAX_OPERATIONS

    def check_limit(self, operation: str):
        """Check if operation limit has been exceeded."""
        self.operations += 1
        if self.operations > self.max_operations:
            raise ValueError(
                f"Operation limit exceeded ({self.max_operations} operations)\n"
                f"This prevents infinite loops. Increase with PATCHPAL_MAX_OPERATIONS env var."
            )

        # Log tool execution with hash-chaining
        try:
            from patchpal.tools.audit import log_tool_execution

            # Parse operation string like "run_shell(date)" or "read_file(/path/to/file)"
            if "(" in operation and operation.endswith(")"):
                tool_name = operation.split("(")[0]
                # Extract parameters (everything between parens)
                params_str = operation[len(tool_name) + 1 : -1]  # Remove "tool_name(" and ")"
                # Store as dict for structured logging
                parameters = {"args": params_str} if params_str else None
                log_tool_execution(tool_name, parameters=parameters, operation_num=self.operations)
            else:
                log_tool_execution(operation, operation_num=self.operations)
        except Exception:
            # Fallback to old-style logging if audit fails
            audit_logger.info(f"Operation {self.operations}/{self.max_operations}: {operation}")

    def reset(self):
        """Reset the operation counter (used in tests)."""
        self.operations = 0


class OutputFilter:
    """Filter verbose command outputs to reduce token usage.

    This class implements Claude Code's strategy of filtering verbose outputs
    to show only relevant information (e.g., test failures, error messages).
    Can save 75% or more on output tokens for verbose commands.
    """

    @staticmethod
    def should_filter(cmd: str) -> bool:
        """Check if a command should have its output filtered.

        Args:
            cmd: The shell command

        Returns:
            True if filtering should be applied
        """
        if not config.FILTER_OUTPUTS:
            return False

        # Test runners - show only failures
        test_patterns = [
            "pytest",
            "npm test",
            "npm run test",
            "yarn test",
            "go test",
            "cargo test",
            "mvn test",
            "gradle test",
            "ruby -I test",
            "rspec",
        ]

        # Version control - limit log output
        vcs_patterns = [
            "git log",
            "git reflog",
        ]

        # Package managers - show only important info
        pkg_patterns = [
            "npm install",
            "pip install",
            "cargo build",
            "go build",
        ]

        all_patterns = test_patterns + vcs_patterns + pkg_patterns
        return any(pattern in cmd for pattern in all_patterns)

    @staticmethod
    def filter_output(cmd: str, output: str) -> str:
        """Filter command output to reduce token usage.

        Args:
            cmd: The shell command
            output: The raw command output

        Returns:
            Filtered output with only relevant information
        """
        if not output or not config.FILTER_OUTPUTS:
            return output

        lines = output.split("\n")
        original_lines = len(lines)

        # Test output - show only failures and summary
        if any(
            pattern in cmd
            for pattern in ["pytest", "npm test", "yarn test", "go test", "cargo test", "rspec"]
        ):
            filtered_lines = []
            in_failure = False
            failure_context = []

            for line in lines:
                # Capture failure indicators
                if any(
                    keyword in line.upper()
                    for keyword in ["FAIL", "ERROR", "FAILED", "✗", "✖", "FAILURE"]
                ):
                    in_failure = True
                    failure_context = [line]
                elif in_failure:
                    # Capture context after failure (up to 10 lines or until next test/blank line)
                    failure_context.append(line)
                    # End failure context on: blank line, next test case, or 10 lines
                    if (
                        not line.strip()
                        or "::" in line
                        or line.startswith("=")
                        or len(failure_context) >= 10
                    ):
                        filtered_lines.extend(failure_context)
                        in_failure = False
                        failure_context = []
                # Always capture summary lines
                elif any(
                    keyword in line.lower()
                    for keyword in ["passed", "failed", "error", "summary", "total"]
                ):
                    filtered_lines.append(line)

            # Add remaining failure context
            if failure_context:
                filtered_lines.extend(failure_context)

            # If we filtered significantly, add header
            if filtered_lines and len(filtered_lines) < original_lines * 0.5:
                header = f"[Filtered test output - showing failures only ({len(filtered_lines)}/{original_lines} lines)]"
                return header + "\n" + "\n".join(filtered_lines)
            else:
                # Not much to filter, return original but truncated if too long
                return OutputFilter._truncate_output(output, lines, original_lines)

        # Git log - limit to reasonable number of commits
        elif "git log" in cmd or "git reflog" in cmd:
            # Take first 50 lines (typically ~5-10 commits with details)
            if len(lines) > 50:
                truncated = "\n".join(lines[:50])
                footer = f"\n[Output truncated: showing first 50/{original_lines} lines. Use --max-count to limit commits]"
                return truncated + footer
            return output

        # Build/install output - show only errors and final status
        elif any(
            pattern in cmd for pattern in ["npm install", "pip install", "cargo build", "go build"]
        ):
            filtered_lines = []

            for line in lines:
                # Keep error/warning lines
                if any(
                    keyword in line.upper()
                    for keyword in ["ERROR", "WARN", "FAIL", "SUCCESSFULLY", "COMPLETE"]
                ):
                    filtered_lines.append(line)
                # Keep final summary lines
                elif any(
                    keyword in line.lower()
                    for keyword in ["installed", "built", "compiled", "finished"]
                ):
                    filtered_lines.append(line)

            if filtered_lines and len(filtered_lines) < original_lines * 0.3:
                header = f"[Filtered build output - showing errors and summary only ({len(filtered_lines)}/{original_lines} lines)]"
                return header + "\n" + "\n".join(filtered_lines)
            else:
                return OutputFilter._truncate_output(output, lines, original_lines)

        # Default: truncate if too long
        return OutputFilter._truncate_output(output, lines, original_lines)

    @staticmethod
    def _truncate_output(output: str, lines: list, original_lines: int) -> str:
        """Truncate output if it exceeds maximum lines.

        Args:
            output: Original output string
            lines: Split lines
            original_lines: Count of original lines

        Returns:
            Truncated output if necessary
        """
        if original_lines > config.MAX_OUTPUT_LINES:
            # Show first and last portions
            keep_start = config.MAX_OUTPUT_LINES // 2
            keep_end = config.MAX_OUTPUT_LINES // 2

            truncated_lines = (
                lines[:keep_start]
                + ["", f"... [truncated {original_lines - config.MAX_OUTPUT_LINES} lines] ...", ""]
                + lines[-keep_end:]
            )

            return "\n".join(truncated_lines)

        return output


# Global operation limiter
_operation_limiter = OperationLimiter()


def reset_operation_counter():
    """Reset the operation counter. Useful for testing or starting new tasks."""
    _operation_limiter.reset()


def get_operation_count() -> int:
    """Get current operation count."""
    return _operation_limiter.operations


def _format_colored_diff(
    old_text: str,
    new_text: str,
    max_lines: int = 50,
    file_path: Optional[str] = None,
    start_line: Optional[int] = None,
) -> str:
    """Format text changes with colors showing actual differences.

    Args:
        old_text: Original text
        new_text: New text
        max_lines: Maximum diff lines to show (default: 50)
        file_path: Optional file path to read full content for accurate line numbers
        start_line: Optional starting line number for context (for edit_file)

    Returns:
        Formatted string with colored unified diff with line numbers
    """

    # If we have a file path, read the full content to get accurate line numbers
    if file_path:
        try:
            p = Path(file_path)
            if not p.is_absolute():
                p = REPO_ROOT / file_path
            if p.exists():
                full_content = p.read_text(encoding="utf-8", errors="replace")
                # Find the position of old_text in the full file
                pos = full_content.find(old_text)
                if pos != -1:
                    # Count lines before the match to get the starting line number
                    start_line = full_content[:pos].count("\n") + 1
        except Exception:
            pass  # If reading fails, fall back to relative line numbers

    # Split into lines for diffing
    old_lines = old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)

    # Use SequenceMatcher for a cleaner diff that shows true changes
    # instead of unified diff which can be confusing with context lines
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)

    result = []
    line_count = 0
    old_line_num = start_line if start_line else 1
    new_line_num = start_line if start_line else 1

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if line_count >= max_lines:
            result.append("   \033[90m... (truncated)\033[0m")
            break

        if tag == "equal":
            # Show context lines in gray (only once, not as -/+)
            for i in range(i1, i2):
                if line_count >= max_lines:
                    break
                # Only show a few context lines at boundaries
                if i < i1 + 2 or i >= i2 - 2:
                    result.append(f"   \033[90m{old_line_num:4d}  {old_lines[i].rstrip()}\033[0m")
                    line_count += 1
                elif i == i1 + 2:
                    # Show ellipsis for skipped context
                    result.append("   \033[90m     ...\033[0m")
                    line_count += 1
                old_line_num += 1
                new_line_num += 1

        elif tag == "delete":
            # Lines only in old (removed)
            for i in range(i1, i2):
                if line_count >= max_lines:
                    break
                result.append(f"   \033[31m{old_line_num:4d} -{old_lines[i].rstrip()}\033[0m")
                old_line_num += 1
                line_count += 1

        elif tag == "insert":
            # Lines only in new (added)
            for j in range(j1, j2):
                if line_count >= max_lines:
                    break
                result.append(f"   \033[32m{new_line_num:4d} +{new_lines[j].rstrip()}\033[0m")
                new_line_num += 1
                line_count += 1

        elif tag == "replace":
            # Lines changed (show old then new)
            for i in range(i1, i2):
                if line_count >= max_lines:
                    break
                result.append(f"   \033[31m{old_line_num:4d} -{old_lines[i].rstrip()}\033[0m")
                old_line_num += 1
                line_count += 1
            for j in range(j1, j2):
                if line_count >= max_lines:
                    break
                result.append(f"   \033[32m{new_line_num:4d} +{new_lines[j].rstrip()}\033[0m")
                new_line_num += 1
                line_count += 1

    # If no diff output (identical content), show a message
    if not result:
        return "   \033[90m(no changes)\033[0m"

    return "\n".join(result)


def _check_git_status() -> dict:
    """Check git repository status."""
    try:
        # Check if we're in a git repo
        result = subprocess.run(
            ["git", "rev-parse", "--git-dir"],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            timeout=5,
        )
        if result.returncode != 0:
            return {"is_repo": False}

        # Get status
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            timeout=5,
        )

        return {
            "is_repo": True,
            "has_uncommitted": bool(result.stdout.strip()),
            "changes": result.stdout.strip().split("\n") if result.stdout.strip() else [],
        }
    except (subprocess.TimeoutExpired, FileNotFoundError, Exception):
        return {"is_repo": False}


def _backup_file(path: Path) -> Optional[Path]:
    """Create backup of file before modification."""
    if not config.ENABLE_BACKUPS or not path.exists():
        return None

    try:
        BACKUP_DIR.mkdir(exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        # Include path structure in backup name to handle same filenames
        # Handle both repo-relative and absolute paths
        if _is_inside_repo(path):
            relative = path.relative_to(REPO_ROOT)
            backup_name = f"{str(relative).replace('/', '_')}.{timestamp}"
        else:
            # For files outside repo, use absolute path in backup name
            backup_name = f"{str(path).replace('/', '_')}.{timestamp}"

        backup_path = BACKUP_DIR / backup_name

        shutil.copy2(path, backup_path)
        return backup_path
    except Exception as e:
        audit_logger.warning(f"BACKUP FAILED: {path} - {e}")
        return None


def _is_sensitive_file(path: Path) -> bool:
    """Check if file contains sensitive data."""
    path_str = str(path).lower()
    return any(pattern in path_str for pattern in SENSITIVE_PATTERNS)


def _is_critical_file(path: Path) -> bool:
    """Check if file is critical infrastructure."""
    path_str = str(path).lower()
    return any(pattern in path_str for pattern in CRITICAL_FILES)


def _is_binary_file(path: Path) -> bool:
    """Check if file is binary."""
    if not path.exists():
        return False

    # Known text file extensions (programming languages and common text formats)
    # Check extension FIRST before trusting MIME types, as MIME detection can be unreliable
    text_extensions = {
        # Programming languages
        ".py",
        ".pyw",
        ".pyx",
        ".pyi",  # Python
        ".js",
        ".mjs",
        ".cjs",
        ".jsx",  # JavaScript
        ".ts",
        ".tsx",
        ".mts",
        ".cts",  # TypeScript
        ".rs",  # Rust
        ".go",  # Go
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cc",
        ".cxx",
        ".hh",
        ".hxx",  # C/C++
        ".java",  # Java
        ".kt",
        ".kts",  # Kotlin
        ".swift",  # Swift
        ".rb",
        ".rake",
        ".gemspec",  # Ruby
        ".php",
        ".phtml",  # PHP
        ".pl",
        ".pm",
        ".t",
        ".pod",  # Perl
        ".lua",  # Lua
        ".r",
        ".R",
        ".rmd",  # R
        ".m",
        ".mm",  # Objective-C
        ".cs",
        ".csx",  # C#
        ".fs",
        ".fsx",
        ".fsi",  # F#
        ".vb",  # Visual Basic
        ".scala",
        ".sc",  # Scala
        ".clj",
        ".cljs",
        ".cljc",
        ".edn",  # Clojure
        ".ex",
        ".exs",  # Elixir
        ".erl",
        ".hrl",  # Erlang
        ".hs",
        ".lhs",  # Haskell
        ".ml",
        ".mli",  # OCaml
        ".jl",  # Julia
        ".nim",  # Nim
        ".v",
        ".sv",
        ".svh",  # Verilog/SystemVerilog
        ".vhd",
        ".vhdl",  # VHDL
        ".zig",  # Zig
        ".d",
        ".di",  # D
        ".dart",  # Dart
        ".elm",  # Elm
        ".gleam",  # Gleam
        # Shell scripts
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".ksh",
        ".csh",
        ".tcsh",
        # Config/markup/data formats
        ".json",
        ".json5",
        ".jsonc",
        ".jsonl",  # JSON
        ".yaml",
        ".yml",  # YAML
        ".toml",  # TOML
        ".xml",
        ".xsl",
        ".xsd",
        ".svg",  # XML
        ".html",
        ".htm",
        ".xhtml",  # HTML
        ".css",
        ".scss",
        ".sass",
        ".less",  # CSS
        ".md",
        ".markdown",
        ".mdown",
        ".mkd",  # Markdown
        ".rst",
        ".rest",  # reStructuredText
        ".tex",
        ".latex",  # LaTeX
        ".txt",
        ".text",  # Plain text
        ".ini",
        ".cfg",
        ".conf",
        ".config",  # Config
        ".properties",  # Java properties
        ".env",
        ".envrc",  # Environment
        ".gitignore",
        ".gitattributes",
        ".gitmodules",  # Git
        ".dockerignore",  # Docker
        # Build/project files
        ".gradle",
        ".gradle.kts",  # Gradle
        ".cmake",  # CMake
        ".mk",
        ".mak",  # Make
        ".ninja",  # Ninja
        ".bazel",
        ".bzl",  # Bazel
        # Other
        ".sql",  # SQL
        ".graphql",
        ".gql",  # GraphQL
        ".proto",  # Protocol Buffers
        ".thrift",  # Thrift
        ".vim",  # Vim script
        ".el",  # Emacs Lisp
        ".diff",
        ".patch",  # Diffs
        ".log",  # Log files
    }

    # Check extension first (case-insensitive)
    ext = path.suffix.lower()
    if ext in text_extensions:
        return False

    # Check for extensionless known text files (like Makefile, Dockerfile)
    stem = path.stem.lower()
    if stem in {
        "makefile",
        "dockerfile",
        "rakefile",
        "gemfile",
        "vagrantfile",
        "readme",
        "license",
        "changelog",
    }:
        return False

    # Text-based application MIME types that should be treated as text
    text_application_mimes = {
        "application/json",
        "application/xml",
        "application/javascript",
        "application/x-yaml",
        "application/x-sh",
        "application/x-shellscript",
        "application/x-python",
        "application/x-perl",
        "application/x-ruby",
        "application/x-php",
    }

    # Check MIME type
    mime_type, _ = mimetypes.guess_type(str(path))
    if mime_type:
        # Allow text/* and whitelisted application/* types
        if mime_type.startswith("text/") or mime_type in text_application_mimes:
            return False
        # For unknown MIME types, fall through to content check
        # Don't immediately reject as binary based on MIME alone

    # Fallback: check for null bytes in first 8KB (reliable binary indicator)
    try:
        with open(path, "rb") as f:
            chunk = f.read(8192)
            return b"\x00" in chunk
    except Exception:
        return True


def _is_inside_repo(path: Path) -> bool:
    """Check if a path is inside the repository."""
    try:
        # Use is_relative_to() for proper path comparison (available in Python 3.9+)
        # This handles case-insensitivity on Windows and symbolic links properly
        path.relative_to(REPO_ROOT)
        return True
    except ValueError:
        return False


def _is_inside_patchpal_dir(path: Path) -> bool:
    """Check if a path is inside the ~/.patchpal directory."""
    try:
        patchpal_root = Path.home() / ".patchpal"
        path.relative_to(patchpal_root)
        return True
    except ValueError:
        return False


# audit.log and its rotated backups (audit.log.1, audit.log.2, ...)
_AUDIT_LOG_NAME = re.compile(r"audit\.log(\.\d+)?")

# Paths PatchPal runs or loads when a session starts, relative to ~/.patchpal
# and to a repository's .patchpal/: custom tools are imported, MCP servers are
# started, and skills are read as prompts
_STARTUP_DIRS = ("tools", "skills")
_STARTUP_FILES = ("mcp-config.json",)


def _is_audit_log(path: Path) -> bool:
    """True if path is a PatchPal audit log (audit.log or a rotated backup)
    anywhere under ~/.patchpal, for any repository."""
    return _is_inside_patchpal_dir(path) and bool(_AUDIT_LOG_NAME.fullmatch(path.name))


def _check_not_audit_log(path: str, p: Path) -> None:
    """Block the file tools from writing or editing the audit log.

    ~/.patchpal is otherwise always writable (for MEMORY.md), so without this
    the agent could rewrite its own audit trail with write_file or edit_file.
    Reading the log is still allowed.

    Raises:
        ValueError: If p is an audit log
    """
    if not _is_audit_log(p):
        return
    try:
        from patchpal.tools.audit import log_action_blocked

        log_action_blocked(
            tool_name="file_access",
            description=f"Write to audit log: {path}",
            reason="audit_log",
        )
    except Exception:
        pass  # Don't fail if audit logging fails
    raise ValueError(f"Writing to the audit log is blocked: {path}")


def _is_startup_path(path: Path) -> bool:
    """True if path is something PatchPal runs or loads when a session starts:
    a file in tools/ or skills/, or mcp-config.json, under ~/.patchpal or the
    repository's .patchpal/."""
    roots = [Path.home() / ".patchpal", REPO_ROOT / ".patchpal"]
    for root in roots:
        try:
            parts = path.relative_to(root.resolve()).parts
        except (ValueError, OSError):
            continue
        if not parts:
            continue
        if parts[0] in _STARTUP_DIRS:
            return True
        if len(parts) == 1 and parts[0] in _STARTUP_FILES:
            return True
    return False


def _check_not_startup_path(path: str, p: Path) -> None:
    """Block the file tools from writing code that PatchPal runs at startup.

    A custom tool in ~/.patchpal/tools/ (or the repository's .patchpal/tools/) is
    imported when the next session starts, with no prompt, so a tool planted by
    the agent would run outside any approval. The same goes for MCP server
    commands in mcp-config.json. Skills are prompts, not code, but are blocked
    too. Reading these paths is still allowed.

    Raises:
        ValueError: If p is a startup path
    """
    if not _is_startup_path(p):
        return
    try:
        from patchpal.tools.audit import log_action_blocked

        log_action_blocked(
            tool_name="file_access",
            description=f"Write to startup path: {path}",
            reason="startup_path",
        )
    except Exception:
        pass  # Don't fail if audit logging fails
    raise ValueError(
        f"Writing to PatchPal's custom tools, skills, or MCP config is blocked: {path}\n"
        f"Add or change these yourself, outside PatchPal"
    )


def _get_permission_pattern_for_path(path: str, resolved_path: Path) -> str:
    """Get permission pattern for a file path (matches Claude Code's behavior).

    For paths outside the repository, uses the directory (like Claude Code shows "tmp/").
    For paths inside the repository, uses the relative path from repo root.

    Args:
        path: Original path string from user
        resolved_path: Resolved absolute path

    Returns:
        Pattern string for permission matching

    Example:
        ../../../../../tmp/test.py -> "tmp/" (directory for files outside repo)
        src/app.py -> "src/app.py" (relative path for files inside repo)
    """
    # If inside repository, use relative path from repo root
    if _is_inside_repo(resolved_path):
        try:
            relative = resolved_path.relative_to(REPO_ROOT)
            # Use forward slashes for cross-platform consistency
            return str(relative).replace("\\", "/")
        except ValueError:
            pass

    # Outside repository: use directory name (match Claude Code)
    # e.g., /tmp/test.py -> "tmp/"
    # e.g., /home/user/other/file.py -> "other/"
    parent = resolved_path.parent
    dir_name = parent.name if parent.name else str(parent)
    return f"{dir_name}/"


def require_permission_for_read(tool_name: str, get_description, get_pattern=None):
    """Decorator to optionally require permission for read operations.

    This decorator only prompts if --require-permission-for-all mode is active.
    For file operations, validates path restrictions (RESTRICT_TO_REPO, ALLOW_SENSITIVE)
    BEFORE prompting for permission to avoid confusing permission prompts for invalid paths.

    Args:
        tool_name: Name of the tool (e.g., 'read_file')
        get_description: Function that takes tool args and returns a description string
        get_pattern: Optional function that takes tool args and returns a pattern string for session grants

    Example:
        @require_permission_for_read('read_file',
                                     get_description=lambda path: f"   Read: {path}",
                                     get_pattern=lambda path: path)
        def read_file(path: str):
            ...
    """
    from functools import wraps

    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            # For file operations, validate path restrictions FIRST
            # This prevents confusing permission prompts for paths that will be rejected anyway
            if tool_name in ("read_file", "read_lines"):
                # Get path from either positional or keyword arguments
                # (LLM calls tools with keyword args, so we need to check both)
                path = None
                if args:
                    path = args[0]
                elif "path" in kwargs:
                    path = kwargs["path"]

                if path:
                    try:
                        # Do early path validation (without must_exist check)
                        expanded_path = os.path.expanduser(path)
                        path_obj = Path(expanded_path)
                        if path_obj.is_absolute():
                            p = path_obj.resolve()
                        else:
                            p = (REPO_ROOT / expanded_path).resolve()

                        # Check repository restriction FIRST (before permission prompt)
                        # Exception: ~/.patchpal directory is always accessible (for MEMORY.md, etc.)
                        if (
                            config.RESTRICT_TO_REPO
                            and not _is_inside_repo(p)
                            and not _is_inside_patchpal_dir(p)
                        ):
                            raise ValueError(
                                f"Access outside repository blocked: {path}\n"
                                f"File location: {p}\n"
                                f"Repository root: {REPO_ROOT}\n"
                                f"Set PATCHPAL_RESTRICT_TO_REPO=false to allow external access, "
                                f"or disable --maximum-security"
                            )

                        # Check sensitive file restriction
                        if _is_sensitive_file(p) and not config.ALLOW_SENSITIVE:
                            raise ValueError(
                                f"Access to sensitive file blocked: {path}\n"
                                f"Set PATCHPAL_ALLOW_SENSITIVE=true to override (not recommended)"
                            )
                    except ValueError:
                        # Re-raise validation errors (they should be shown to user)
                        raise
                    except Exception:
                        # Ignore other errors (e.g., path doesn't exist yet) - will be handled by actual function
                        pass

            # Only check permission if --require-permission-for-all is active
            if not _REQUIRE_PERMISSION_FOR_ALL:
                return func(*args, **kwargs)

            # Get the permission manager
            try:
                permission_manager = _get_permission_manager()

                # Get description and pattern
                description = get_description(*args, **kwargs)
                pattern = get_pattern(*args, **kwargs) if get_pattern else None

                # Request permission with pattern for granular session grants
                if not permission_manager.request_permission(
                    tool_name, description, pattern=pattern
                ):
                    return "Operation cancelled by user."

            except Exception as e:
                # If permission check fails, print warning but continue
                print(f"Warning: Permission check failed: {e}")

            # Execute the tool
            return func(*args, **kwargs)

        return wrapper

    return decorator


def _check_path(path: str, must_exist: bool = True) -> Path:
    """
    Validate and resolve a path.

    Args:
        path: Path to validate (relative, absolute, or with ~ for home directory)
        must_exist: Whether the file must exist

    Returns:
        Resolved Path object

    Raises:
        ValueError: If path validation fails

    Note:
        Can access files anywhere on the system (repository or outside).
        Sensitive files (.env, credentials) are always blocked for safety.
        Use PATCHPAL_RESTRICT_TO_REPO=true to limit access to repository only.
    """
    # Expand ~ for home directory first
    expanded_path = os.path.expanduser(path)

    # Resolve path (handle both absolute and relative paths)
    path_obj = Path(expanded_path)
    if path_obj.is_absolute():
        p = path_obj.resolve()
    else:
        p = (REPO_ROOT / expanded_path).resolve()

    # Check if access is restricted to repository
    # Exception: ~/.patchpal directory is always accessible (for MEMORY.md, etc.)
    if config.RESTRICT_TO_REPO and not _is_inside_repo(p) and not _is_inside_patchpal_dir(p):
        raise ValueError(
            f"Access outside repository blocked: {path}\n"
            f"File location: {p}\n"
            f"Repository root: {REPO_ROOT}\n"
            f"Set PATCHPAL_RESTRICT_TO_REPO=false to allow external access, "
            f"or disable --maximum-security"
        )

    # Check if file is sensitive FIRST (regardless of whether it exists)
    # This prevents attempts to read/write sensitive files
    if _is_sensitive_file(p) and not config.ALLOW_SENSITIVE:
        error_msg = (
            f"Access to sensitive file blocked: {path}\n"
            f"Set PATCHPAL_ALLOW_SENSITIVE=true to override (not recommended)"
        )
        # Log blocked access to sensitive file
        try:
            from patchpal.tools.audit import log_action_blocked

            log_action_blocked(
                tool_name="file_access",
                description=f"File access: {path}",
                reason="sensitive_file",
                pattern=str(p),
            )
        except Exception:
            pass  # Don't fail if audit logging fails
        raise ValueError(error_msg)

    # Check if file exists when required
    if must_exist and not p.is_file():
        raise ValueError(f"File not found: {path}")

    return p


# Document text extraction functions (shared by web_fetch and read_file)


def pdf_backend() -> Optional[str]:
    """Return the PDF library to use: "pymupdf", "pdfium", "pypdf", or None if none installed.

    Preference order: PyMuPDF (optional, AGPL-3.0), pypdfium2 (optional, Apache-2.0/BSD),
    then pypdf (pure Python, a core dependency).
    """
    if PYMUPDF_AVAILABLE:
        return "pymupdf"
    if PYPDFIUM2_AVAILABLE:
        return "pdfium"
    if PYPDF_AVAILABLE:
        return "pypdf"
    return None


def pdfium_page_text(page) -> str:
    """Extract the text of a pypdfium2 page (PDFium uses CRLF line endings)."""
    textpage = page.get_textpage()
    try:
        return textpage.get_text_range().replace("\r\n", "\n").replace("\r", "\n")
    finally:
        textpage.close()


def extract_text_from_pdf(content: bytes, source: str = "document") -> str:
    """Extract text from PDF content.

    Uses PyMuPDF if installed (optional: pip install "patchpal[pdf]"), otherwise pypdfium2
    if installed (optional: pip install "patchpal[pdfium]"), otherwise pypdf.

    Args:
        content: PDF file content as bytes
        source: Source description (for error messages)

    Returns:
        Extracted text content

    Raises:
        ValueError: If no PDF library is available or extraction fails
    """
    backend = pdf_backend()

    if backend == "pymupdf":
        try:
            pdf_document = pymupdf.open(stream=content, filetype="pdf")
            text_parts = []
            for page_num in range(pdf_document.page_count):
                page = pdf_document[page_num]
                text_parts.append(page.get_text())
            pdf_document.close()
            return "\n".join(text_parts)
        except Exception as e:
            raise ValueError(f"PDF extraction failed: {e}\nSource: {source}")

    if backend == "pdfium":
        try:
            pdf_document = pypdfium2.PdfDocument(content)
            try:
                return "\n".join(pdfium_page_text(page) for page in pdf_document)
            finally:
                pdf_document.close()
        except Exception as e:
            raise ValueError(f"PDF extraction failed: {e}\nSource: {source}")

    if backend == "pypdf":
        try:
            import io

            import pypdf

            reader = pypdf.PdfReader(io.BytesIO(content))
            return "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as e:
            raise ValueError(f"PDF extraction failed: {e}\nSource: {source}")

    raise ValueError(
        "PDF extraction not available - no PDF library installed\n"
        "Install with: pip install pypdf cryptography"
    )


def extract_text_from_docx(content: bytes, source: str = "document") -> str:
    """Extract text from DOCX content.

    Args:
        content: DOCX file content as bytes
        source: Source description (for error messages)

    Returns:
        Extracted text content

    Raises:
        ValueError: If python-docx is not available
    """
    if not PYTHON_DOCX_AVAILABLE:
        raise ValueError(
            "DOCX extraction not available - python-docx not installed\n"
            "Install with: pip install python-docx"
        )

    try:
        import io

        doc = docx.Document(io.BytesIO(content))
        text_parts = []
        for paragraph in doc.paragraphs:
            text_parts.append(paragraph.text)
        return "\n".join(text_parts)
    except Exception as e:
        raise ValueError(f"DOCX extraction failed: {e}\nSource: {source}")


def pptx_shape_texts(shapes) -> list:
    """Return the text of PPTX shapes in slide order.

    Includes text inside grouped shapes, table cells (one row per line, cells joined
    with " | ") and chart titles, which top-level shape.text misses.
    """
    texts = []
    for shape in shapes:
        try:
            if hasattr(shape, "shapes"):  # Group shape
                texts.extend(pptx_shape_texts(shape.shapes))
            elif getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    cells = [cell.text.strip() for cell in row.cells]
                    if any(cells):
                        texts.append(" | ".join(cells))
            elif getattr(shape, "has_chart", False):
                chart = shape.chart
                if chart.has_title and chart.chart_title.has_text_frame:
                    title = chart.chart_title.text_frame.text.strip()
                    if title:
                        texts.append(f"[Chart: {title}]")
            elif getattr(shape, "has_text_frame", False):
                if shape.text_frame.text.strip():
                    texts.append(shape.text_frame.text)
        except Exception:
            continue  # Skip shapes python-pptx can't read
    return texts


def extract_text_from_pptx(content: bytes, source: str = "document") -> str:
    """Extract text from PPTX content.

    Args:
        content: PPTX file content as bytes
        source: Source description (for error messages)

    Returns:
        Extracted text content with slide numbers

    Raises:
        ValueError: If python-pptx is not available
    """
    if not PYTHON_PPTX_AVAILABLE:
        raise ValueError(
            "PPTX extraction not available - python-pptx not installed\n"
            "Install with: pip install python-pptx"
        )

    try:
        import io

        prs = pptx.Presentation(io.BytesIO(content))
        text_parts = []
        for slide_num, slide in enumerate(prs.slides, 1):
            text_parts.append(f"\n--- Slide {slide_num} ---")
            text_parts.extend(pptx_shape_texts(slide.shapes))
        return "\n".join(text_parts)
    except Exception as e:
        raise ValueError(f"PPTX extraction failed: {e}\nSource: {source}")
