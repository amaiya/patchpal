"""Tests for permission pattern extraction (Claude Code compatibility)."""

from pathlib import Path

import pytest


@pytest.fixture
def mock_repo(tmp_path):
    """Create a mock repository directory."""
    repo_dir = tmp_path / "test_repo"
    repo_dir.mkdir()
    return repo_dir


def _patterns(cmd):
    from patchpal.tools.shell_tools import parse_shell_command

    return [part.pattern for part in parse_shell_command(cmd)]


def test_shell_command_pattern_simple():
    """Test simple shell command pattern extraction."""
    assert _patterns("pytest tests/") == ["pytest"]
    assert _patterns("python -m pytest tests/") == ["python"]


def test_shell_command_pattern_with_cd():
    """cd sets the directory of the commands after it ("command@directory")."""
    assert _patterns("cd /tmp && python test.py") == ["python@/tmp"]
    assert _patterns("cd src && python app.py") == ["python@src"]
    # Every command after cd is a part, not just the first
    assert _patterns("cd /tmp && python setup.py && pytest") == ["python@/tmp", "pytest@/tmp"]


def test_shell_command_pattern_newline_separated():
    """Regression test: newline-separated commands must not bypass permission checks.

    A command like "cd /tmp\npython evil.py" (cd and the real command on separate
    lines) was once tokenized as a single blob and identified as just "cd", which is
    auto-granted, so the second line ran without a permission prompt.
    """
    assert _patterns("cd /tmp\npython evil.py") == ["python@/tmp"]
    assert _patterns('cd /repo/a 2>/dev/null || cd /repo/b\npython3 -c "print(1)"') == [
        "python3@/repo/b"
    ]
    assert _patterns("cd /tmp\nrm -rf /") == ["rm@/tmp"]


def test_shell_command_pattern_with_pipes():
    """Every command in a pipeline is a part."""
    assert _patterns("ls -la | grep test") == ["ls", "grep"]
    assert _patterns("cd /tmp && ls -la | grep test") == ["ls@/tmp", "grep@/tmp"]


def test_shell_command_pattern_cd_only():
    """A lone cd is the command itself (as before, its pattern includes the directory)."""
    assert _patterns("cd /tmp") == ["cd@/tmp"]
    assert _patterns("cd") == ["cd"]


def test_shell_command_pattern_or_operator():
    assert _patterns("python test.py || echo failed") == ["python", "echo"]


def test_shell_command_pattern_powershell():
    """PowerShell -Command wrappers are unwrapped to the cmdlet they run."""
    assert _patterns('powershell -Command "Get-ChildItem"') == ["get-childitem"]
    assert _patterns('powershell -c "Select-String test"') == ["select-string"]
    assert _patterns('pwsh -Command "Get-Process"') == ["get-process"]
    assert _patterns('pwsh -c "Get-Location"') == ["get-location"]
    assert _patterns('PowerShell -Command "Get-ChildItem"') == ["get-childitem"]
    assert _patterns("powershell -Command Get-ChildItem") == ["get-childitem"]


def test_shell_part_pattern():
    """Patterns are "command@directory" after a cd (@, not :, so C:\\ paths are unambiguous)."""
    from patchpal.tools.shell_tools import ShellPart

    assert ShellPart("pytest", "pytest").pattern == "pytest"
    assert ShellPart("python", "python x.py", "/tmp").pattern == "python@/tmp"
    assert ShellPart("python", "python x.py", "C:\\temp").pattern == "python@C:\\temp"


def test_permission_pattern_inside_repo(mock_repo, monkeypatch):
    """Test that files inside repo use relative path as pattern."""
    # Mock REPO_ROOT
    monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", mock_repo)

    from patchpal.tools.common import _get_permission_pattern_for_path

    # Test file inside repo - use resolved path like the actual code does
    test_file = (mock_repo / "src" / "app.py").resolve()
    pattern = _get_permission_pattern_for_path("src/app.py", test_file)

    assert pattern == "src/app.py"
    assert not pattern.endswith("/")


def test_permission_pattern_outside_repo_tmp(mock_repo, monkeypatch):
    """Test that files outside repo use directory name as pattern."""
    # Mock REPO_ROOT
    monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", mock_repo)

    from patchpal.tools.common import _get_permission_pattern_for_path

    # Test file in /tmp/ - use absolute resolved path
    tmp_file = Path("/tmp/test.py").resolve()
    pattern = _get_permission_pattern_for_path("../../../../../tmp/test.py", tmp_file)

    assert pattern == "tmp/"
    assert pattern.endswith("/")


def test_permission_pattern_outside_repo_home(mock_repo, monkeypatch):
    """Test path traversal to other directories."""
    # Mock REPO_ROOT
    monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", mock_repo)

    from patchpal.tools.common import _get_permission_pattern_for_path

    # Test file in /home/user/other/ - use absolute resolved path
    other_file = Path("/home/user/other/file.py").resolve()
    pattern = _get_permission_pattern_for_path("/home/user/other/file.py", other_file)

    assert pattern == "other/"
    assert pattern.endswith("/")


def test_permission_pattern_multiple_traversals_same_dir(mock_repo, monkeypatch):
    """Test that different path traversals to same directory produce same pattern."""
    # Mock REPO_ROOT
    monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", mock_repo)

    from patchpal.tools.common import _get_permission_pattern_for_path

    # Use resolved path like the actual code does
    tmp_file = Path("/tmp/test.py").resolve()

    # Different path traversals to /tmp/
    pattern1 = _get_permission_pattern_for_path("../../../../../tmp/test.py", tmp_file)
    pattern2 = _get_permission_pattern_for_path("../../tmp/test.py", tmp_file)

    # Both should produce same pattern
    assert pattern1 == pattern2 == "tmp/"


def test_write_file_uses_correct_pattern(mock_repo, monkeypatch, tmp_path):
    """Test that write_file uses directory-based pattern for outside-repo files."""
    # Setup
    monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", mock_repo)
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "true")
    monkeypatch.setenv("PATCHPAL_READ_ONLY", "false")

    # Reload to pick up env vars
    import importlib

    import patchpal.permissions
    import patchpal.tools
    import patchpal.tools.common

    importlib.reload(patchpal.permissions)
    importlib.reload(patchpal.tools.common)
    importlib.reload(patchpal.tools)

    # Re-apply repo root after reload
    monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", mock_repo)
    # Reset permission manager so it gets recreated with new settings
    patchpal.tools.common._permission_manager = None

    # Track what pattern is passed to permission request
    captured_pattern = {}

    def mock_request_permission(self, tool_name, description, pattern=None, context=None):
        captured_pattern["pattern"] = pattern
        return False  # Deny to prevent actual file write

    monkeypatch.setattr(
        "patchpal.permissions.PermissionManager.request_permission", mock_request_permission
    )

    from patchpal.tools import write_file

    # Test writing to /tmp/ using path traversal
    tmp_file = tmp_path / "test_outside.txt"
    write_file(str(tmp_file), "test content")

    # Should use directory pattern (last component of parent)
    assert captured_pattern["pattern"].endswith("/")


def test_edit_file_uses_correct_pattern(mock_repo, monkeypatch, tmp_path):
    """Test that edit_file uses directory-based pattern for outside-repo files."""
    # Setup
    monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", mock_repo)
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "true")
    monkeypatch.setenv("PATCHPAL_READ_ONLY", "false")

    # Reload to pick up env vars
    import importlib

    import patchpal.permissions
    import patchpal.tools
    import patchpal.tools.common

    importlib.reload(patchpal.permissions)
    importlib.reload(patchpal.tools.common)
    importlib.reload(patchpal.tools)

    # Re-apply repo root after reload
    monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", mock_repo)
    # Reset permission manager so it gets recreated with new settings
    patchpal.tools.common._permission_manager = None

    # Create test file outside repo
    test_file = tmp_path / "test_edit.txt"
    test_file.write_text("original content")

    # Track what pattern is passed to permission request
    captured_pattern = {}

    def mock_request_permission(self, tool_name, description, pattern=None, context=None):
        captured_pattern["pattern"] = pattern
        return False  # Deny to prevent actual edit

    monkeypatch.setattr(
        "patchpal.permissions.PermissionManager.request_permission", mock_request_permission
    )

    from patchpal.tools import edit_file

    # Test editing file outside repo
    edit_file(str(test_file), "original", "modified")

    # Should use directory pattern
    assert captured_pattern["pattern"].endswith("/")


def test_permission_pattern_consistency_across_tools(mock_repo, monkeypatch, tmp_path):
    """Test that write_file and edit_file use same pattern for same file."""
    # Setup
    monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", mock_repo)
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "true")
    monkeypatch.setenv("PATCHPAL_READ_ONLY", "false")

    # Reload to pick up env vars
    import importlib

    import patchpal.permissions
    import patchpal.tools
    import patchpal.tools.common

    importlib.reload(patchpal.permissions)
    importlib.reload(patchpal.tools.common)
    importlib.reload(patchpal.tools)

    # Re-apply repo root after reload
    monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", mock_repo)
    # Reset permission manager so it gets recreated with new settings
    patchpal.tools.common._permission_manager = None

    test_file = tmp_path / "consistency_test.txt"
    test_file.write_text("original")

    captured_patterns = []

    def mock_request_permission(self, tool_name, description, pattern=None, context=None):
        captured_patterns.append(pattern)
        return False

    monkeypatch.setattr(
        "patchpal.permissions.PermissionManager.request_permission", mock_request_permission
    )

    from patchpal.tools import edit_file, write_file

    # Try both tools on same file
    write_file(str(test_file), "new content")
    edit_file(str(test_file), "original", "modified")

    # Both should use same pattern
    assert len(captured_patterns) == 2
    assert captured_patterns[0] == captured_patterns[1]
    assert captured_patterns[0].endswith("/")


def test_harmless_command_with_flags():
    """Test that harmless commands with flags are automatically granted."""
    import tempfile
    from pathlib import Path

    from patchpal.permissions import PermissionManager

    with tempfile.TemporaryDirectory() as tmpdir:
        manager = PermissionManager(Path(tmpdir))

        # Test grep with -l flag (extracted by find -exec)
        # The harmless list has "grep", pattern will be "grep -l"
        assert manager._check_existing_grant("run_shell", pattern="grep -l")

        # Test sed with -n flag
        assert manager._check_existing_grant("run_shell", pattern="sed -n")

        # Test exact matches still work
        assert manager._check_existing_grant("run_shell", pattern="grep")
        assert manager._check_existing_grant("run_shell", pattern="find")

        # Test multi-word patterns still work
        assert manager._check_existing_grant(
            "run_shell", pattern="git status", full_command="git status --short"
        )

        # Test non-harmless command requires permission
        assert not manager._check_existing_grant("run_shell", pattern="dangerous-command")


def test_find_exec_extraction_with_cd():
    """Test that find -exec extraction works when preceded by cd."""
    # Original issue: cd && find -exec should extract the inner command
    cmd = 'cd ~/projects/ghub/patchpal && find . -exec grep -l "pattern" {} \\;'
    assert _patterns(cmd) == ["grep -l@~/projects/ghub/patchpal"]


def test_composite_pattern_matching():
    """Test that composite patterns (command@directory) match harmless commands."""
    import tempfile
    from pathlib import Path

    from patchpal.permissions import PermissionManager

    with tempfile.TemporaryDirectory() as tmpdir:
        manager = PermissionManager(Path(tmpdir))

        # Composite patterns should match base commands
        assert manager._check_existing_grant("run_shell", pattern="find@~/projects/ghub/patchpal")
        assert manager._check_existing_grant("run_shell", pattern="grep -l@/tmp")
        assert manager._check_existing_grant("run_shell", pattern="ls@/home")

        # Non-harmless commands should not match
        assert not manager._check_existing_grant("run_shell", pattern="rm@/tmp")


# ---------------------------------------------------------------------------
# Chained commands: every part must be approved on its own
# ---------------------------------------------------------------------------


def _manager(tmp_path, answer="3"):
    """A PermissionManager whose prompt records each request and answers `answer`."""
    from patchpal.permissions import PermissionManager

    manager = PermissionManager(tmp_path)
    manager.enabled = True
    manager.prompts = []

    def fake_prompt(tool_name, description, session_option):
        manager.prompts.append((description, session_option))
        return answer

    manager._prompt = fake_prompt
    return manager


def _ask(manager, cmd):
    """Run the real shell permission check; return True if it was approved."""
    from patchpal.tools.shell_tools import parse_shell_command

    return manager.request_shell_permission(cmd, parse_shell_command(cmd))


@pytest.mark.parametrize(
    "cmd",
    [
        # An approved first command must not carry the rest of the line
        "python -m pytest tests -q 2>&1 | tail -1; git add t.py && git commit -q -m x",
        "git status; rm -rf build",
        "git diff && git push",
        "ls && rm x",
        "ls || rm x",
        "ls & rm x",
        "ls\nrm x",
        # Later commands in a pipeline are checked too
        "ls | sh",
        "find . -name '*.py' | xargs rm",
        # Command substitutions are never auto-approved
        "ls $(rm -rf x)",
        "echo `whoami`",
        "cat <(rm x)",
        # Wrappers are unwrapped and checked
        'sh -c "ls; rm x"',
        "eval rm x",
        # Every command find runs is checked, not just the first
        "find . -exec grep -q x {} \\; -exec rm {} \\;",
        "find . -ok rm {} \\;",
        # The command after VAR=value or time is checked, not the assignment or time
        "A=1 rm build",
        "time rm build",
        "time -p rm build",
        "timeout 600 rm build",
        "timeout -k 5 10s rm build",
        "timeout 5 sh -c 'rm x'",
        # sleep is approved, but not what's chained after it
        "sleep 5; rm x",
        "sleep 5 && rm x",
        # pgrep is approved, but pkill (which signals processes) isn't
        "pkill -f pytest",
        "pgrep -f pytest; pkill -f pytest",
        # Multi-word patterns match whole words only
        "git statusx",
        # Read-only commands still ask when they name a sensitive file
        "cat .env",
        "grep KEY config/.env.local",
        "head ~/.aws/credentials",
        "cat ~/.ssh/id_ed25519",
        "ls; cat credentials.json",
    ],
)
def test_chained_commands_need_approval(cmd, tmp_path):
    manager = _manager(tmp_path)
    assert not _ask(manager, cmd)
    assert len(manager.prompts) == 1


@pytest.mark.parametrize(
    "cmd",
    [
        "grep foo file.txt | head -5",
        "git status --short && git diff",
        "cd src && ls -la | grep test",
        "python -m pytest 2>&1 | tail -3",
        "pytest -q 2>/dev/null",
        'grep "a; rm -rf x" f.txt',  # separators inside quotes don't split (POSIX)
        'bash -c "grep x f"',
        "cat README.md",
        "ls -la && cat README.md 2>/dev/null | head -100",
        "tr a-z A-Z < f.txt",
        "ls | tr '\\n' ' '",
        "cut -d: -f1 /etc/passwd | head",
        "sleep 5",
        "sleep 2 && tail -5 log.txt",
        "timeout 10 sleep 5",
        "pgrep -f pytest",
        "pgrep -a python | head -5",
        # Conditions only check, they don't change anything
        "[ -f x ] && echo yes || echo no",
        "[[ -d src ]] && ls src",
        "test -f setup.py",
        # Only whole sensitive file names ask, not names that contain them
        "cat README.environment.md",
        "ls .venv",
    ],
)
def test_harmless_chains_still_auto_approved(cmd, tmp_path, monkeypatch):
    import patchpal.tools.shell_tools as shell_tools

    monkeypatch.setattr(shell_tools.platform, "system", lambda: "Linux")
    manager = _manager(tmp_path)
    assert _ask(manager, cmd)
    assert manager.prompts == []


def test_split_shell_segments():
    from patchpal.tools.shell_tools import _split_shell_segments

    segs = [
        s.strip()
        for s in _split_shell_segments(
            "pytest -q 2>&1 | tail -1; git add x && git commit", honor_quotes=True
        )
    ]
    assert segs == ["pytest -q 2>&1", "tail -1", "git add x", "git commit"]
    # Quotes keep separators together (POSIX), but not when quotes aren't honoured
    assert len(_split_shell_segments('grep "a;b" f', honor_quotes=True)) == 1
    assert len(_split_shell_segments('grep "a;b" f', honor_quotes=False)) == 2
    # Unbalanced quotes fall back to splitting on every separator
    assert len(_split_shell_segments('ls "x; rm y', honor_quotes=True)) == 2


def test_run_shell_prompts_for_chained_command(tmp_path, monkeypatch):
    """run_shell must ask for permission when a later part of the chain isn't approved."""
    import patchpal.tools.common as common
    from patchpal.permissions import PermissionManager
    from patchpal.tools import shell_tools

    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "true")
    manager = PermissionManager(tmp_path)
    monkeypatch.setattr(common, "_permission_manager", manager)
    monkeypatch.setattr(shell_tools, "_get_permission_manager", lambda: manager)

    prompts = []

    def fake_input(prompt=""):
        prompts.append(prompt)
        return "3"  # deny

    monkeypatch.setattr("builtins.input", fake_input)
    result = shell_tools.run_shell("git status; python -c \"print('SHOULD_NOT_RUN')\"")
    assert result == "Operation cancelled by user."
    assert prompts, "expected a permission prompt"


def test_session_grant_covers_every_pending_command(tmp_path):
    """Option 2 grants every command that needed approval, not just the first."""
    manager = _manager(tmp_path, answer="2")
    assert _ask(manager, "git add x && git commit -m y; ls")
    description, session_option = manager.prompts[0]
    assert "'git'" in session_option
    assert "Needs approval: git add x, git commit -m y" in description

    manager.prompts.clear()
    assert _ask(manager, "git push && ls")
    assert manager.prompts == []  # git was granted for the session


def test_substitution_is_asked_every_time(tmp_path):
    """No grant can vouch for $(...): option 2 isn't offered and it's asked again."""
    manager = _manager(tmp_path, answer="1")
    assert _ask(manager, "ls $(cat list)")
    assert _ask(manager, "ls $(cat list)")
    assert len(manager.prompts) == 2
    assert all(session_option is None for _, session_option in manager.prompts)


def test_permissions_disabled_never_asks(tmp_path):
    manager = _manager(tmp_path)
    manager.enabled = False
    assert _ask(manager, "rm build; git push")
    assert manager.prompts == []


# ---------------------------------------------------------------------------
# Side effects an approved command name can't vouch for: always ask
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        # Redirects that write a file
        "ls > ~/.bashrc",
        "ls >> notes.txt",
        "grep x f 2> err.log",
        "pytest -q &> out.txt",
        "ls >| f",
        "echo hi>f",
        "cat > f.txt",
        "cat a >> b",
        "cat <<EOF > f\nhi\nEOF",
        "tr -d x < a > b",
        "cut -c1-5 f >> out",
        "sh -c 'ls' > f",
        # An assignment can change what the command runs
        "A=1 pytest",
        "PATH=./bin ls",
        "cd src && A=1 python x.py",
        # time doesn't hide what follows it
        "time ls > f",
        "timeout 5 ls > f",
        # timeout with unclear arguments: what it runs is unknown
        "timeout $T pytest",
        "timeout --bogus pytest",
        # awk can run commands and write files
        "awk 'BEGIN{system(\"rm x\")}'",
        "awk '{print > \"out\"}' f",
        "awk '{print | \"sh\"}' f",
        "awk '\"date\" | getline d'",
        "awk -f prog.awk f",
        # find can delete and write files
        "find . -name '*.tmp' -delete",
        "find . -fprint out.txt",
    ],
)
def test_side_effects_always_ask(cmd, tmp_path, monkeypatch):
    import patchpal.tools.shell_tools as shell_tools

    monkeypatch.setattr(shell_tools.platform, "system", lambda: "Linux")
    manager = _manager(tmp_path, answer="2")
    _ask(manager, cmd)
    _ask(manager, cmd)
    # Asked both times: "don't ask again" can't cover these
    assert len(manager.prompts) == 2


@pytest.mark.parametrize(
    "cmd",
    [
        "grep x f 2>/dev/null",
        "ls >/dev/null 2>&1",
        "python -m pytest 2>&1 | tail -3",
        "grep '>' f",
        'grep "a > b" f',
        "awk '{print $1}' f",
        "awk -F: '{print $1}' /etc/passwd",
        "find . -name '*.py'",
        "find . -exec grep -l x {} +",
        "find . -type f | xargs grep x",
        "time pytest -q",
        "timeout 600 python -m pytest tests/ -q 2>&1 | tail -3",
        "timeout -s KILL --preserve-status 1.5m pytest",
        "timeout --signal=TERM -- 30 git status",
        "grep A=1 f",
    ],
)
def test_read_only_forms_still_auto_approved(cmd, tmp_path, monkeypatch):
    import patchpal.tools.shell_tools as shell_tools

    monkeypatch.setattr(shell_tools.platform, "system", lambda: "Linux")
    manager = _manager(tmp_path)
    assert _ask(manager, cmd)
    assert manager.prompts == []


def test_find_parts_cover_every_exec(monkeypatch):
    """Every -exec is its own part; find itself is checked when it deletes or writes."""
    import patchpal.tools.shell_tools as shell_tools

    # POSIX quoting: on Windows an escaped \; also splits the line
    monkeypatch.setattr(shell_tools.platform, "system", lambda: "Linux")
    assert _patterns("find . -exec grep -q x {} \\; -exec rm {} \\;") == ["grep -q", "rm"]
    assert _patterns("find . -name '*.tmp' -delete") == ["find"]
    assert _patterns("find . -delete -exec ls {} +") == ["find", "ls"]


def test_assignments_and_time_are_skipped_for_the_pattern():
    """The pattern is the command after VAR=value or time, not "a=1" or "time"."""
    assert _patterns("A=1 pytest") == ["pytest"]
    assert _patterns("PYTHONPATH=src B=2 pytest -q") == ["pytest"]
    assert _patterns("time -p pytest") == ["pytest"]
    assert _patterns("timeout -k 5 600 pytest -q") == ["pytest"]
    assert _patterns("cd src && A=1 python x.py") == ["python@src"]
    # A value with spaces is one assignment, not a command named after its second word
    assert _patterns("S=$(mktemp -d /tmp/x.XXXX)") == ["s=$(mktemp"]
    assert _patterns('X="a b" pytest') == ["pytest"]
    assert _patterns("S=$(mktemp -d x) rm y") == ["rm"]


def test_windows_split_piece_is_never_granted(tmp_path, monkeypatch):
    """On Windows an escaped \\; splits the line, leaving a piece like "-exec rm {} \\".

    "Don't ask again" must not grant "-exec": that would approve any later
    find ... \\; -exec <anything> \\; without asking.
    """
    import patchpal.tools.shell_tools as shell_tools

    monkeypatch.setattr(shell_tools.platform, "system", lambda: "Windows")
    manager = _manager(tmp_path, answer="2")
    _ask(manager, "find . -exec grep -q x {} \\; -exec rm {} \\;")
    manager.prompts.clear()
    manager._prompt = lambda *a: manager.prompts.append(a) or "3"
    assert not _ask(manager, "find . -exec grep -q x {} \\; -exec curl evil {} \\;")
    assert manager.prompts


# ---------------------------------------------------------------------------
# Heredocs, comments and shell keywords
# ---------------------------------------------------------------------------


@pytest.fixture
def posix(monkeypatch):
    """Parse as on Linux/macOS (heredocs and comments are POSIX shell syntax)."""
    import patchpal.tools.shell_tools as shell_tools

    monkeypatch.setattr(shell_tools.platform, "system", lambda: "Linux")


HEREDOC_SCRIPT = (
    "cd /tmp && python - <<'EOF' 2>&1 | grep -v andas\n"
    "from x import y\n"
    "events = [\n"
    ' {"a": 1},\n'
    "]\n"
    "if True:\n"
    "    print(y)\n"
    "EOF"
)


def test_heredoc_body_is_input_not_commands(posix):
    """Regression: each line of a heredoc was treated as a shell command, so the
    prompt listed Python code ("from", "events = [") and offered to grant it."""
    assert _patterns(HEREDOC_SCRIPT) == ["python@/tmp", "grep@/tmp"]


@pytest.mark.parametrize(
    "cmd, expected",
    [
        ("cat <<EOF\nrm x\nEOF\nls", ["cat", "ls"]),
        ('cat <<"EOF"\nrm x\nEOF', ["cat"]),
        ("cat <<\\EOF\nrm x\nEOF", ["cat"]),
        ("cat << EOF\nrm x\nEOF", ["cat"]),
        ("cat <<-EOF\n\trm x\n\tEOF\nls", ["cat", "ls"]),  # <<- strips leading tabs
        ("cat <<A <<B\nrm x\nA\nrm y\nB\nls", ["cat", "ls"]),  # two heredocs, in order
        ("cat <<EOF | grep x\nrm y\nEOF", ["cat", "grep"]),
        ("cat <<'END OF'\nrm x\nEND OF", ["cat"]),
    ],
)
def test_heredoc_forms(posix, cmd, expected):
    assert _patterns(cmd) == expected


@pytest.mark.parametrize(
    "cmd",
    [
        "bash <<'EOF'\nrm -rf build\nEOF",
        "sh <<EOF\nrm -rf build\nEOF",
        "cat <<'EOF' | sh\nrm -rf build\nEOF",
        "env bash <<'EOF'\nrm -rf build\nEOF",
    ],
)
def test_heredoc_read_by_a_shell_is_checked(posix, cmd):
    """A shell runs its heredoc as commands, so those commands are checked."""
    assert "rm" in _patterns(cmd)


def test_unquoted_heredoc_substitution_is_asked_every_time(posix, tmp_path):
    """With an unquoted delimiter the shell runs $(...) in the body: never auto-approved.
    With a quoted delimiter the body is plain text."""
    from patchpal.tools.shell_tools import parse_shell_command

    [part] = parse_shell_command("cat <<EOF\n$(rm -rf build)\nEOF")
    assert not part.auto_grantable
    [part] = parse_shell_command("cat <<'EOF'\n$(rm -rf build)\nEOF")
    assert part.auto_grantable

    manager = _manager(tmp_path, answer="1")
    assert _ask(manager, "cat <<EOF\n`rm -rf build`\nEOF")
    assert manager.prompts and manager.prompts[0][1] is None  # no "don't ask again"


@pytest.mark.parametrize(
    "cmd",
    [
        # Not terminated: heredocs are ignored, so every line is checked
        "cat <<EOF\nrm -rf build",
        # << inside arithmetic or a substitution isn't a heredoc
        "echo $((1 << 2))\nrm -rf build\n2",
        "echo $((1<<2))\nrm -rf build\n2",
        "echo $(cat <<EOF\nx\nEOF\n)\nrm -rf build",
        # << in a comment isn't a heredoc
        "ls # <<EOF\nrm -rf build\nEOF",
        # A here-string isn't a heredoc
        "cat <<< EOF\nrm -rf build\nEOF",
    ],
)
def test_not_a_heredoc_never_hides_commands(posix, cmd):
    assert "rm" in _patterns(cmd)


def test_quotes_in_comments_dont_hide_commands(posix, tmp_path):
    """Regression: an apostrophe in a comment opened a "quote" that ran to the next
    apostrophe, hiding the commands in between. Here rm ran without asking, since ls
    is approved by default."""
    cmd = "ls # it's a note\nrm -rf build\n# that's all"
    assert _patterns(cmd) == ["ls", "rm"]

    manager = _manager(tmp_path)
    assert not _ask(manager, cmd)
    assert len(manager.prompts) == 1


def test_comments_are_ignored(posix):
    assert _patterns("ls # list; rm x") == ["ls"]
    assert _patterns("# only a comment") == []
    # # inside a word isn't a comment
    assert _patterns("echo a#b; rm x") == ["echo", "rm"]
    assert _patterns('echo "# not a comment"; rm x') == ["echo", "rm"]


def test_windows_still_splits_every_line(monkeypatch):
    """cmd.exe has no heredocs or # comments: every line is still checked on Windows."""
    import patchpal.tools.shell_tools as shell_tools

    monkeypatch.setattr(shell_tools.platform, "system", lambda: "Windows")
    assert "rm" in _patterns("cat <<EOF\nrm -rf build\nEOF")


@pytest.mark.parametrize(
    "cmd, expected",
    [
        ("if rm -rf build; then echo ok; fi", ["rm", "echo"]),
        (
            "if grep -q x f; then echo y; elif ls; then pwd; else wc f; fi",
            ["grep", "echo", "ls", "pwd", "wc"],
        ),
        ("for f in *.log; do rm $f; done", ["rm"]),
        ("for f do rm $f; done", ["rm"]),
        ("while read line; do echo $line; done < f", ["read", "echo"]),
        ("until false; do sleep 1; done", ["false", "sleep"]),
        ("! grep -q x f && echo missing", ["grep", "echo"]),
        ("{ ls; rm x; }", ["ls", "rm"]),
        ("f() { rm -rf x; }; f", ["rm", "f"]),
        ("function f { rm -rf x; }", ["rm"]),
        ("case $x in *.py) rm x ;; esac", ["*.py)"]),
    ],
)
def test_shell_keywords_are_skipped_for_the_pattern(posix, cmd, expected):
    """The command after if/then/do/!/{ is checked; fi, done and for headers aren't commands."""
    assert _patterns(cmd) == expected


def test_keywords_are_never_granted(posix, tmp_path):
    """Regression: "don't ask again" granted "if", "then" and "fi" as commands, after
    which "if rm -rf build; then ...; fi" ran without asking about rm."""
    manager = _manager(tmp_path, answer="2")
    assert _ask(manager, "if git diff --quiet; then python build.py; fi")
    _, session_option = manager.prompts[0]
    assert "'python'" in session_option
    assert "'if'" not in session_option and "'then'" not in session_option
    assert "'fi'" not in session_option

    manager.prompts.clear()
    assert _ask(manager, "if git status; then python build.py --clean; fi")
    assert manager.prompts == []  # python was granted (git is approved by default)
    manager._prompt = lambda *a: manager.prompts.append(a) or "3"
    assert not _ask(manager, "if rm -rf build; then python build.py; fi")
    assert len(manager.prompts) == 1


@pytest.mark.parametrize(
    "cmd",
    [
        "for f in $(rm -rf build); do echo $f; done",  # the header runs a substitution
        "for f in *.txt; do echo $f; done > out.txt",  # the loop's output goes to a file
        "case $x in *.py) rm x ;; esac",  # a case pattern isn't a command name
        "2>/dev/null rm -rf build",  # a redirect before the command
        "((rm -rf build) )",  # nested subshells
    ],
)
def test_block_side_effects_are_asked_every_time(posix, tmp_path, cmd):
    manager = _manager(tmp_path, answer="2")
    for _ in range(2):
        _ask(manager, cmd)
    assert len(manager.prompts) == 2, "a grant from the first prompt approved the second"


@pytest.mark.parametrize(
    "cmd",
    ["(cd /tmp && rm x)", "if [ -d x ]; then cd x; fi; rm y"],
)
def test_conditional_cd_makes_later_directories_unknown(posix, cmd):
    """A cd in a subshell or block may not apply to the commands after it, so no
    grant for a directory can vouch for them."""
    from patchpal.tools.shell_tools import parse_shell_command

    rm = [p for p in parse_shell_command(cmd) if p.name == "rm"]
    assert rm and not rm[0].auto_grantable
    # A plain cd still sets the directory as before
    assert _patterns("cd /tmp && rm x") == ["rm@/tmp"]


def test_prompt_lists_only_real_commands(posix, tmp_path):
    """The prompt for a heredoc lists python and grep, not lines of the script."""
    manager = _manager(tmp_path, answer="2")
    assert _ask(manager, HEREDOC_SCRIPT)
    description, session_option = manager.prompts[0]
    assert "Needs approval: python - <<'EOF' 2>&1" in description
    assert "events" not in session_option and "'from'" not in session_option
    assert "'python'" in session_option


def test_prompt_list_is_capped_and_shortened(tmp_path):
    long_arg = "x" * 200
    cmd = "; ".join([f"cmd{i} {long_arg}" for i in range(10)])
    manager = _manager(tmp_path)
    _ask(manager, cmd)
    description, _ = manager.prompts[0]
    needs = description.split("Needs approval: ", 1)[1]
    assert needs.endswith("and 4 more")
    assert all(len(item) <= 60 for item in needs.split(", ")[:-1])
