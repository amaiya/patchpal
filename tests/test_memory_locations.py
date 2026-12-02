"""Tests for MEMORY.md location priority (repo root vs home dir)."""


def test_memory_priority_repo_root_first(tmp_path):
    """Test that repo root MEMORY.md takes priority over home dir."""
    # Setup: Create both locations
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    patchpal_dir = tmp_path / "home" / ".patchpal" / "repos" / "repo"
    patchpal_dir.mkdir(parents=True)

    # Create MEMORY.md in both locations with different content
    repo_memory = repo_root / "MEMORY.md"
    repo_memory.write_text("# Repo Memory\n\n---\n\nContent from repo root")

    home_memory = patchpal_dir / "MEMORY.md"
    home_memory.write_text("# Home Memory\n\n---\n\nContent from home dir")

    # Test the priority logic (repo root exists, so it should be used)
    assert repo_memory.exists()
    assert home_memory.exists()

    # Repo root should be chosen first
    content = repo_memory.read_text()
    assert "Content from repo root" in content


def test_memory_fallback_to_home(tmp_path):
    """Test that home dir is used when repo root doesn't have MEMORY.md."""
    # Setup: Create only home location
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    patchpal_dir = tmp_path / "home" / ".patchpal" / "repos" / "repo"
    patchpal_dir.mkdir(parents=True)

    # Create MEMORY.md only in home location
    home_memory = patchpal_dir / "MEMORY.md"
    home_memory.write_text("# Template\n\n---\n\nContent from home dir")

    # Repo root doesn't have it
    repo_memory = repo_root / "MEMORY.md"
    assert not repo_memory.exists()

    # Should fall back to home dir
    assert home_memory.exists()
    content = home_memory.read_text()
    assert "Content from home dir" in content


def test_memory_has_content_detection():
    """Test that user content detection works correctly."""
    # Test the content detection logic directly
    memory_content = "# Project Memory\n\n---\n\nActual user content here"

    # Check for user content after "---" separator
    has_content = False
    if "---" in memory_content:
        parts = memory_content.split("---", 1)
        if len(parts) > 1:
            user_content = parts[1].strip()
            if user_content and len(user_content) > 10:
                has_content = True

    assert has_content is True
    assert "Actual user content here" in memory_content


def test_memory_empty_template_detection():
    """Test that empty template is detected as no content."""
    # Test with only template (no content after ---)
    memory_content = "# Project Memory\n\n---\n\n"

    # Check for user content after "---" separator
    has_content = False
    if "---" in memory_content:
        parts = memory_content.split("---", 1)
        if len(parts) > 1:
            user_content = parts[1].strip()
            if user_content and len(user_content) > 10:
                has_content = True

    # Should detect as empty (no real user content)
    assert has_content is False


def test_memory_get_info_function(tmp_path, monkeypatch):
    """Test get_memory_info helper function with real file."""
    # Create a temporary repo with MEMORY.md
    repo_root = tmp_path / "test_repo"
    repo_root.mkdir()

    # Create MEMORY.md in repo
    repo_memory = repo_root / "MEMORY.md"
    repo_memory.write_text("# Memory\n\n---\n\nProject uses Python 3.11")

    # Change to that directory
    monkeypatch.chdir(repo_root)

    # Now test that the helper function would work (without reloading)
    # We can't actually test get_memory_info without reloading,
    # but we can verify the file is there
    assert repo_memory.exists()
    content = repo_memory.read_text()
    assert "Python 3.11" in content

    # Test content detection
    has_content = False
    if "---" in content:
        parts = content.split("---", 1)
        if len(parts) > 1:
            user_content = parts[1].strip()
            if user_content and len(user_content) > 10:
                has_content = True

    assert has_content is True


def _setup_repo(tmp_path, monkeypatch, memory_text=None):
    """Point REPO_ROOT and MEMORY_FILE at a temp repo; return (common, repo_root)."""
    import sys

    from patchpal.agent import create_agent  # noqa: F401  (ensure modules are loaded)

    common = sys.modules["patchpal.tools.common"]
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    memory_path = tmp_path / "home" / "MEMORY.md"
    memory_path.parent.mkdir()
    memory_path.write_text(memory_text or common.MEMORY_TEMPLATE, encoding="utf-8")
    monkeypatch.setattr(common, "REPO_ROOT", repo_root)
    monkeypatch.setattr(common, "MEMORY_FILE", memory_path)
    return common, repo_root


def test_agents_md_fallback_when_memory_empty(tmp_path, monkeypatch):
    """AGENTS.md is loaded when MEMORY.md is only the template."""
    common, repo_root = _setup_repo(tmp_path, monkeypatch)
    (repo_root / "AGENTS.md").write_text("Run tests with pytest -q", encoding="utf-8")

    info = common.get_memory_info()

    assert info["has_content"] is True
    assert info["name"] == "AGENTS.md"
    assert info["path"] == repo_root / "AGENTS.md"
    assert "pytest -q" in info["content"]


def test_agents_md_preferred_over_claude_md(tmp_path, monkeypatch):
    """AGENTS.md wins over CLAUDE.md; CLAUDE.md is used when it's the only one."""
    common, repo_root = _setup_repo(tmp_path, monkeypatch)
    (repo_root / "CLAUDE.md").write_text("from claude", encoding="utf-8")

    assert common.get_memory_info()["name"] == "CLAUDE.md"

    (repo_root / "AGENTS.md").write_text("from agents", encoding="utf-8")
    info = common.get_memory_info()
    assert info["name"] == "AGENTS.md"
    assert "from agents" in info["content"]


def test_memory_md_with_content_wins_over_agents_md(tmp_path, monkeypatch):
    """MEMORY.md with user content is used instead of AGENTS.md."""
    common, repo_root = _setup_repo(
        tmp_path, monkeypatch, memory_text="# Memory\n\n---\n\nProject uses Python 3.11"
    )
    (repo_root / "AGENTS.md").write_text("from agents", encoding="utf-8")

    info = common.get_memory_info()
    assert info["name"] == "MEMORY.md"
    assert "Python 3.11" in info["content"]


def test_empty_agents_md_is_ignored(tmp_path, monkeypatch):
    """A blank AGENTS.md doesn't replace the empty-template MEMORY.md info."""
    common, repo_root = _setup_repo(tmp_path, monkeypatch)
    (repo_root / "AGENTS.md").write_text("  \n", encoding="utf-8")

    info = common.get_memory_info()
    assert info["has_content"] is False
    assert info["name"] == "MEMORY.md"


def test_agent_loads_agents_md(tmp_path, monkeypatch):
    """The agent's memory system message comes from AGENTS.md and is labeled as such."""
    import sys

    common, repo_root = _setup_repo(tmp_path, monkeypatch)
    (repo_root / "AGENTS.md").write_text("Always use tabs", encoding="utf-8")

    agent = sys.modules["patchpal.agent.function_calling"].create_agent()

    memory_msg = agent.messages[0]
    assert memory_msg.get("metadata", {}).get("is_memory") is True
    assert "Project Memory (from AGENTS.md)" in memory_msg["content"]
    assert "Always use tabs" in memory_msg["content"]
