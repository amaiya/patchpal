"""Regression tests for find() glob matching with max_depth and hidden parents.

Covers:
* "**" matches zero or more folders anywhere in the pattern (leading, middle,
  trailing), so depth limited results agree with unlimited results.
* Patterns are anchored at the search root, so "sub/*" does not match
  other/sub/nested.py.
* Forms such as "./**/*" and "**//*.py" behave like "**/*" and "**/*.py".
* A hidden folder above the project does not stop find() or get_repo_map()
  from descending, while hidden folders inside the project stay excluded
  from depth limited searches.
"""

import os
from pathlib import Path

import pytest

import patchpal.tools.common as common
import patchpal.tools.find_tool as find_tool
import patchpal.tools.repo_map as repo_map

TREE = [
    "top.py",
    "top.txt",
    "a.py",
    "sub/a.py",
    "sub/a.txt",
    "sub/test_a.py",
    "sub/deep/b.py",
    "sub/deep/b.txt",
    "sub/deep/deeper/c.py",
    "src/test_root.py",
    "src/one/test_one.py",
    "src/one/two/test_two.py",
    "src/one/two/three/x.py",
    "other/sub/nested.py",
    "other/sub/deep/n.py",
    "sub/.dot.py",
]

PATTERNS = [
    "**/*",
    "**/*.py",
    "**/test_*.py",
    "**/[ab].py",
    "./**/*",
    "**//*.py",
    "**/**/*.py",
    "sub/**/*",
    "sub/**/*.py",
    "src/**/test_*.py",
    "sub/**/**/c.py",
    "**/deep/**",
    "sub/**",
    "src/**",
    "**",
    "sub/*",
    "./sub/*.py",
    "*/a.py",
    "sub/*/b.py",
    "sub/a.py",
    "*.py",
    "[st]*.py",
    "other/**/*",
]


def make_tree(root: Path, files=TREE) -> Path:
    for name in files:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    return root


def use_root(monkeypatch, root: Path) -> None:
    monkeypatch.chdir(root)
    for mod in (common, find_tool, repo_map):
        monkeypatch.setattr(mod, "REPO_ROOT", root)


def run_find(pattern, depth=None, path=None):
    find_tool._operation_limiter.operations = 0
    out = find_tool.find(pattern, path=path, max_depth=depth)
    if out.startswith("No files found matching pattern"):
        return set()
    # find() prints OS paths (sub\a.py on Windows); compare with forward slashes
    return {
        line.replace("\\", "/") for line in out.splitlines() if line and not line.startswith("[")
    }


def visible(paths):
    """Drop paths inside hidden folders, which depth limited walks skip."""
    return {p for p in paths if not any(part.startswith(".") for part in Path(p).parts[:-1])}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = make_tree(tmp_path / "repo")
    use_root(monkeypatch, root)
    return root


@pytest.mark.parametrize("pattern", PATTERNS)
def test_depth_limited_matches_unlimited(repo, pattern):
    unlimited = visible(run_find(pattern))
    limited = run_find(pattern, depth=10)
    assert limited == unlimited


def test_middle_double_star_includes_zero_folders(repo):
    got = run_find("sub/**/*", depth=3)
    assert {
        "sub/a.py",
        "sub/a.txt",
        "sub/test_a.py",
        "sub/deep/b.py",
        "sub/deep/deeper/c.py",
    } <= got
    assert not any(p.startswith("other/") for p in got)
    got = run_find("src/**/test_*.py", depth=3)
    assert got == {"src/test_root.py", "src/one/test_one.py", "src/one/two/test_two.py"}


def test_leading_double_star_includes_top_level(repo):
    for depth in (0, 1, 3):
        assert "top.py" in run_find("**/*", depth=depth)
        assert "top.py" in run_find("**/*.py", depth=depth)
    assert run_find("**/*", depth=0) == {"top.py", "top.txt", "a.py"}


def test_trailing_double_star_includes_files(repo):
    expected = {
        "sub/a.py",
        "sub/a.txt",
        "sub/test_a.py",
        "sub/.dot.py",
        "sub/deep/b.py",
        "sub/deep/b.txt",
        "sub/deep/deeper/c.py",
    }
    assert run_find("sub/**", depth=3) == expected
    assert run_find("sub/**") == expected
    assert "top.py" in run_find("**")


def test_pattern_is_anchored_at_search_root(repo):
    assert run_find("sub/*", depth=2) == {"sub/a.py", "sub/a.txt", "sub/test_a.py", "sub/.dot.py"}
    assert "other/sub/nested.py" not in run_find("sub/*", depth=2)
    assert "other/sub/nested.py" not in run_find("./sub/*.py", depth=2)


def test_normalized_forms_match_plain_forms(repo):
    for depth in (None, 3):
        assert run_find("./**/*", depth=depth) == run_find("**/*", depth=depth)
        assert run_find("**//*.py", depth=depth) == run_find("**/*.py", depth=depth)


def test_trailing_slash_selects_directories_only(repo):
    assert run_find("sub/", depth=3) == set()
    assert run_find("sub/") == set()


@pytest.mark.parametrize("pattern", ["/etc/passwd", "\\etc\\*", "//server/share/*"])
@pytest.mark.parametrize("depth", [None, 3])
def test_absolute_patterns_are_rejected(repo, pattern, depth):
    with pytest.raises(ValueError, match="Absolute patterns are not supported"):
        run_find(pattern, depth=depth)


@pytest.mark.parametrize("pattern", ["C:/Users/*", "c:secret.txt", "sub/D:/x/*", "C:\\x\\*"])
def test_drive_letter_patterns_are_rejected_with_windows_paths(monkeypatch, pattern):
    # On Windows, os.path.join(root, "C:") restarts at drive C:, so any segment
    # with a drive letter would leave the search directory. Use ntpath's rules
    # so this runs on every platform.
    import ntpath

    monkeypatch.setattr(find_tool.os.path, "splitdrive", ntpath.splitdrive)
    with pytest.raises(ValueError, match="Absolute patterns are not supported"):
        find_tool._reject_absolute_pattern(pattern)
    find_tool._reject_absolute_pattern("sub/**/*.py")  # relative patterns pass


@pytest.mark.skipif(os.name != "nt", reason="drive letters only exist on Windows")
def test_drive_letter_pattern_is_rejected_on_windows(repo):
    drive = os.path.splitdrive(str(repo))[0]
    with pytest.raises(ValueError, match="Absolute patterns are not supported"):
        run_find(f"{drive}/*")


def test_literal_folder_names_match_case_exactly(repo):
    # isdir() ignores case on Windows and macOS; the match must not
    for depth in (None, 3):
        assert run_find("Sub/*.py", depth=depth) == set()
        assert run_find("SUB/a.py", depth=depth) == set()
        assert run_find("sub/A.py", depth=depth) == set()
        assert run_find("sub/a.py", depth=depth) == {"sub/a.py"}


HIDDEN_INSIDE = [".git/objects/ab/object", ".venv/lib/pkg.py", "sub/.cache/nested/data"]


GIT_TREE = [
    "top.py",
    ".git/config",
    ".git/HEAD",
    ".git/objects/ab/object",
    ".github/workflows/ci.yml",
    "vendor/lib/.git",  # a submodule or worktree has a .git file
    "vendor/lib/mod.py",
]


@pytest.fixture
def git_repo(tmp_path, monkeypatch):
    root = make_tree(tmp_path / "repo", GIT_TREE)
    use_root(monkeypatch, root)
    return root


@pytest.mark.parametrize("pattern", ["**/*", "**", "*", "**/config", "*/config", "**/*/HEAD"])
def test_unlimited_search_skips_git_unless_named(git_repo, pattern):
    got = run_find(pattern)
    assert not any(".git" in p.split("/") for p in got), got


def test_unlimited_search_keeps_other_hidden_folders(git_repo):
    assert run_find("**/*") == {
        "top.py",
        ".github/workflows/ci.yml",
        "vendor/lib/mod.py",
    }
    assert run_find("**/*.yml") == {".github/workflows/ci.yml"}


def test_git_is_searched_when_named(git_repo):
    assert run_find(".git/config") == {".git/config"}
    assert run_find(".git/*") == {".git/config", ".git/HEAD"}
    assert run_find(".git/**") == {".git/config", ".git/HEAD", ".git/objects/ab/object"}
    assert run_find("**/.git/config") == {".git/config"}
    assert run_find("vendor/lib/.git") == {"vendor/lib/.git"}
    assert run_find("**/*", path=".git") == {
        ".git/config",
        ".git/HEAD",
        ".git/objects/ab/object",
    }


@pytest.mark.parametrize("parent", ["visible", ".hidden"])
def test_hidden_parent_does_not_block_find(tmp_path, monkeypatch, parent):
    root = make_tree(
        tmp_path / parent / "repo", ["top.py", "sub/a.py", "sub/deep/b.py"] + HIDDEN_INSIDE
    )
    use_root(monkeypatch, root)
    assert run_find("**/*", depth=0) == {"top.py"}
    assert run_find("**/*", depth=1) == {"top.py", "sub/a.py"}
    assert run_find("**/*", depth=3) == {"top.py", "sub/a.py", "sub/deep/b.py"}
    assert run_find("*", depth=3) == {"top.py", "sub/a.py", "sub/deep/b.py"}


@pytest.mark.parametrize("parent", ["visible", ".hidden"])
def test_hidden_folders_inside_project_stay_excluded(tmp_path, monkeypatch, parent):
    root = make_tree(tmp_path / parent / "repo", ["top.py", "sub/a.py"] + HIDDEN_INSIDE)
    use_root(monkeypatch, root)
    got = run_find("**/*", depth=5) | run_find("*", depth=5)
    assert got == {"top.py", "sub/a.py"}
    walked = {p.relative_to(root).as_posix() for p in common.depth_limited_walk(root, 5)}
    assert not any(w.startswith((".git/", ".venv/", "sub/.cache/")) for w in walked)


def analyzed_count(output: str) -> int:
    # "Repository Map (N files analyzed, showing M):"
    return int(output.split("(", 1)[1].split(" ", 1)[0])


@pytest.mark.parametrize("parent", ["visible", ".hidden"])
@pytest.mark.parametrize("depth", [None, 3])
def test_hidden_parent_does_not_empty_repo_map(tmp_path, monkeypatch, parent, depth):
    root = tmp_path / parent / "repo"
    (root / "sub").mkdir(parents=True)
    (root / "top.py").write_text("def top():\n    pass\n")
    (root / "sub" / "nested.py").write_text("def nested():\n    pass\n")
    (root / ".hidden_pkg").mkdir()
    (root / ".hidden_pkg" / "secret.py").write_text("def secret():\n    pass\n")
    use_root(monkeypatch, root)
    repo_map.clear_repo_map_cache()
    collected = []

    # Record the files that get_repo_map collects, independently of whether
    # tree-sitter parsing is available in this environment.
    def record_structure(file_path, max_symbols=20, _internal_call=False):
        collected.append(Path(file_path).as_posix())
        return "Functions (1):"

    monkeypatch.setattr(repo_map, "code_structure", record_structure)
    out = repo_map.get_repo_map(max_depth=depth).replace("\\", "/")
    repo_map.clear_repo_map_cache()
    assert sorted(collected) == ["sub/nested.py", "top.py"], collected
    assert analyzed_count(out) == 2, out
    assert "top.py" in out and "sub/nested.py" in out
    assert "secret.py" not in out


def make_symlink_tree(tmp_path):
    """real/inside.py and real/sub/deep.py, with linkdir -> real inside the repo
    and outlink -> a folder outside the repo. real/loop -> .. forms a loop.

    Skips the test where symlinks cannot be created (Windows without admin
    rights or Developer Mode)."""
    root = tmp_path / "repo"
    (root / "real" / "sub").mkdir(parents=True)
    (root / "real" / "inside.py").write_text("x")
    (root / "real" / "sub" / "deep.py").write_text("x")
    (root / "other").mkdir()
    (root / "other" / "o.py").write_text("x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "out.py").write_text("x")
    try:
        os.symlink("real", root / "linkdir")
        os.symlink(outside, root / "outlink")
        os.symlink("..", root / "real" / "loop")
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"Cannot create symlinks here: {e}")
    return root


def test_symlinked_folder_named_in_pattern_is_followed(tmp_path, monkeypatch):
    root = make_symlink_tree(tmp_path)
    use_root(monkeypatch, root)
    assert run_find("linkdir/*") == {"linkdir/inside.py"}
    assert run_find("linkdir/**/*") == {"linkdir/inside.py", "linkdir/sub/deep.py"}
    assert run_find("linkdir/sub/*") == {"linkdir/sub/deep.py"}
    assert run_find("*/inside.py") == {"linkdir/inside.py", "real/inside.py"}
    assert run_find("outlink/*") == {"outlink/out.py"}
    assert run_find("outlink/**/*") == {"outlink/out.py"}


def test_symlinked_folder_as_search_path(tmp_path, monkeypatch):
    root = make_symlink_tree(tmp_path)
    use_root(monkeypatch, root)
    expected = {"real/inside.py", "real/sub/deep.py"}
    assert run_find("**/*", path="linkdir") == expected
    assert run_find("*", path="linkdir") == expected
    assert run_find("**/*.py", path="linkdir") == expected
    assert run_find("**/*", path="linkdir", depth=3) >= {"real/sub/deep.py"}
    assert run_find("**/*", path="outlink") == {"out.py"}


def test_double_star_does_not_descend_into_symlinked_folders(tmp_path, monkeypatch):
    root = make_symlink_tree(tmp_path)
    use_root(monkeypatch, root)
    assert run_find("**/inside.py") == {"real/inside.py"}
    assert run_find("**/*") == {"other/o.py", "real/inside.py", "real/sub/deep.py"}
    assert run_find("real/**/*") == {"real/inside.py", "real/sub/deep.py"}


def test_symlink_loop_through_named_folder_ends(tmp_path, monkeypatch):
    root = make_symlink_tree(tmp_path)
    use_root(monkeypatch, root)
    # real/loop points at the repo root, which holds only folders at its top level
    assert run_find("real/loop/*") == set()
    assert run_find("real/loop/other/*") == {"real/loop/other/o.py"}
    got = run_find("real/loop/**/*")
    assert "real/loop/real/inside.py" in got
    assert "real/loop/real/sub/deep.py" in got
    # The loop leads back to real/loop, which "**" does not enter again
    assert not any(p.startswith("real/loop/real/loop/") for p in got)
    got = run_find("real/loop/*/**/*")
    assert not any(p.startswith("real/loop/real/loop/real/loop/") for p in got)
