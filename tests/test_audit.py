"""Tests for the hash-chained audit log: chain integrity, truncation detection,
user identity, and full shell commands."""

import importlib
import json
import logging

import pytest

from patchpal.tools import audit


@pytest.fixture
def audit_log(tmp_path, monkeypatch):
    """Send hash-chained audit entries to a fresh file, with chain state saved
    and restored so the real log's chain isn't left with a gap."""
    # Other tests delete patchpal modules from sys.modules, so use the audit
    # module that's loaded now (the one run_shell and friends will import)
    global audit
    audit = importlib.import_module("patchpal.tools.audit")

    log_file = tmp_path / "audit.log"
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))

    from patchpal.tools.common import audit_logger

    monkeypatch.setattr(audit_logger, "handlers", [handler])
    monkeypatch.setattr(audit_logger, "propagate", False)
    monkeypatch.setattr(audit_logger, "level", logging.INFO)
    # monkeypatch restores these after the test
    monkeypatch.setattr(audit, "_prev_hash", None)
    monkeypatch.setattr(audit, "_session_id", None)
    monkeypatch.setattr(audit, "_last_event_type", None)
    yield log_file
    handler.close()


def _session(n_actions=3):
    audit.log_session_start(model="test")
    for i in range(n_actions):
        audit.log_tool_execution("run_shell", {"args": f"echo {i}"}, operation_num=i + 1)
    audit.log_session_end(total_operations=n_actions)


def _lines(log_file):
    return log_file.read_text(encoding="utf-8").splitlines()


def test_complete_session_verifies(audit_log):
    _session()
    [result] = audit.verify_audit_log(audit_log)
    assert result["status"] == "ok"
    assert result["entries"] == 5


def test_edited_entry_is_broken(audit_log):
    _session()
    lines = _lines(audit_log)
    lines[2] = lines[2].replace("echo 1", "echo X")
    audit_log.write_text("\n".join(lines) + "\n")
    [result] = audit.verify_audit_log(audit_log)
    assert result["status"] == "broken"


def test_deleted_middle_entry_is_broken(audit_log):
    _session()
    lines = _lines(audit_log)
    del lines[2]
    audit_log.write_text("\n".join(lines) + "\n")
    [result] = audit.verify_audit_log(audit_log)
    assert result["status"] == "broken"


def test_truncated_end_is_incomplete(audit_log):
    _session()
    lines = _lines(audit_log)
    audit_log.write_text("\n".join(lines[:-2]) + "\n")
    [result] = audit.verify_audit_log(audit_log)
    assert result["status"] == "incomplete"


def test_second_agent_in_same_process_continues_the_chain(audit_log):
    """An agent started later in the same session can't hide the end of the earlier one."""
    _session()
    _session()
    lines = _lines(audit_log)
    second_start = json.loads(lines[5].split(" - INFO - ", 1)[1])
    assert second_start["event_type"] == "SESSION_START"
    assert "prev_hash" in second_start
    [result] = audit.verify_audit_log(audit_log)
    assert result["status"] == "ok"
    # Cutting the first agent's tail out from the middle now breaks the chain
    del lines[3:5]
    audit_log.write_text("\n".join(lines) + "\n")
    assert audit.verify_audit_log(audit_log)[0]["status"] == "broken"


def test_session_end_logged_at_exit(audit_log):
    audit.log_session_start(model="test")
    audit.log_tool_execution("read_file", {"args": "x"}, operation_num=1)
    assert audit.verify_audit_log(audit_log)[0]["status"] == "incomplete"
    audit._log_session_end_at_exit()
    [result] = audit.verify_audit_log(audit_log)
    assert result["status"] == "ok"
    last = json.loads(_lines(audit_log)[-1].split(" - INFO - ", 1)[1])
    assert last["outcome"] == "exit"
    # Nothing more is logged if SESSION_END is already the last entry
    audit._log_session_end_at_exit()
    assert len(_lines(audit_log)) == 3


def test_rotated_files_are_read_oldest_first(audit_log):
    _session()
    lines = _lines(audit_log)
    (audit_log.parent / "audit.log.1").write_text("\n".join(lines[:3]) + "\n")
    audit_log.write_text("\n".join(lines[3:]) + "\n")
    [result] = audit.verify_audit_log(audit_log)
    assert result["status"] == "ok"


def test_plain_text_lines_are_skipped(audit_log):
    _session()
    lines = _lines(audit_log)
    lines.insert(2, "2026-01-01 00:00:00,000 - INFO - USER_PROMPT: hello")
    audit_log.write_text("\n".join(lines) + "\n")
    assert audit.verify_audit_log(audit_log)[0]["status"] == "ok"


def test_old_logs_with_a_chain_per_agent_start_still_verify(audit_log):
    """Older versions restarted the chain at each SESSION_START."""
    _session()
    audit._prev_hash = None  # mimic the old reset
    _session()
    results = audit.verify_audit_log(audit_log)
    assert [r["status"] for r in results] == ["ok", "ok"]


def test_audit_user_env_takes_precedence(audit_log, monkeypatch):
    monkeypatch.setenv("USER", "root")
    monkeypatch.setenv("PATCHPAL_AUDIT_USER", "alice")
    assert audit.get_user_identity() == "alice"
    monkeypatch.delenv("PATCHPAL_AUDIT_USER")
    assert audit.get_user_identity() == "root"


def test_full_shell_command_is_logged(audit_log, monkeypatch, tmp_path):
    common = importlib.import_module("patchpal.tools.common")
    shell_tools = importlib.import_module("patchpal.tools.shell_tools")

    monkeypatch.setattr(common, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(audit.config.__class__, "AUDIT_LOG_FULL", property(lambda self: True))
    monkeypatch.setattr(
        shell_tools,
        "_get_permission_manager",
        lambda: type("PM", (), {"request_shell_permission": lambda self, *a: True})(),
    )
    cmd = "echo " + "a" * 120 + " && echo done"
    shell_tools.run_shell(cmd)
    entries = [json.loads(line.split(" - INFO - ", 1)[1]) for line in _lines(audit_log)]
    [execution] = [e for e in entries if e["event_type"] == "TOOL_EXECUTION"]
    assert execution["parameters"]["args"] == cmd


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """A temporary home with a ~/.patchpal audit log, and a repo outside it."""
    home = tmp_path / "home"
    log = home / ".patchpal" / "repos" / "x" / "audit.log"
    log.parent.mkdir(parents=True)
    log.write_text("original\n")
    (log.parent / "audit.log.1").write_text("rotated\n")
    (log.parent / "MEMORY.md").write_text("notes\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Path.home() on Windows
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")
    common = importlib.import_module("patchpal.tools.common")
    monkeypatch.setattr(common, "REPO_ROOT", repo)
    monkeypatch.setattr(common, "_permission_manager", None)
    return log


@pytest.mark.parametrize("name", ["audit.log", "audit.log.1"])
def test_file_tools_cannot_write_the_audit_log(fake_home, name):
    file_writing = importlib.import_module("patchpal.tools.file_writing")
    target = fake_home.parent / name
    before = target.read_text()
    with pytest.raises(ValueError, match="audit log is blocked"):
        file_writing.write_file(str(target), "forged\n")
    with pytest.raises(ValueError, match="audit log is blocked"):
        file_writing.edit_file(str(target), before.strip(), "forged")
    assert target.read_text() == before


def test_file_tools_can_still_read_the_audit_log_and_write_memory(fake_home):
    file_reading = importlib.import_module("patchpal.tools.file_reading")
    file_writing = importlib.import_module("patchpal.tools.file_writing")
    assert "original" in file_reading.read_file(str(fake_home))
    memory = fake_home.parent / "MEMORY.md"
    file_writing.write_file(str(memory), "updated\n")
    assert memory.read_text() == "updated\n"


@pytest.mark.parametrize(
    "cmd",
    [
        "rm ~/.patchpal/repos/x/audit.log",
        "echo x >> audit.log",
        "truncate -s0 audit.log",
        "sed -i '5d' audit.log",
    ],
)
def test_shell_commands_that_modify_the_audit_log_are_blocked(fake_home, cmd):
    shell_tools = importlib.import_module("patchpal.tools.shell_tools")
    with pytest.raises(ValueError, match="modifies the audit log"):
        shell_tools.run_shell(cmd)
    assert fake_home.read_text() == "original\n"


@pytest.mark.parametrize(
    "cmd",
    [
        "tail -5 audit.log",
        "grep SESSION audit.log | head",
        "grep x audit.log 2>/dev/null",
    ],
)
def test_shell_commands_that_read_the_audit_log_are_allowed(cmd):
    shell_tools = importlib.import_module("patchpal.tools.shell_tools")
    assert not shell_tools._modifies_audit_log(cmd)


@pytest.mark.parametrize(
    "where, relative",
    [
        ("home", ".patchpal/tools/evil.py"),
        ("home", ".patchpal/mcp-config.json"),
        ("repo", ".patchpal/tools/sub/evil.py"),
        ("repo", ".patchpal/skills/x/SKILL.md"),
    ],
)
def test_file_tools_cannot_write_startup_paths(fake_home, where, relative):
    """A planted custom tool or MCP server would run, unprompted, in the next session."""
    common = importlib.import_module("patchpal.tools.common")
    file_writing = importlib.import_module("patchpal.tools.file_writing")
    root = fake_home.parents[3] if where == "home" else common.REPO_ROOT
    target = root / relative
    with pytest.raises(ValueError, match="custom tools, skills, or MCP config"):
        file_writing.write_file(str(target), "x = 1\n")
    assert not target.exists()


@pytest.mark.parametrize("relative", ["tools/evil.py", "src/mcp-config.json"])
def test_file_tools_can_write_similar_repo_paths(fake_home, relative):
    """Only .patchpal/ startup paths are blocked, not ordinary repo files."""
    common = importlib.import_module("patchpal.tools.common")
    file_writing = importlib.import_module("patchpal.tools.file_writing")
    target = common.REPO_ROOT / relative
    file_writing.write_file(str(target), "x = 1\n")
    assert target.read_text() == "x = 1\n"


def _events(log_file):
    entries = [json.loads(line.split(" - INFO - ", 1)[1]) for line in _lines(log_file)]
    return [
        (e["event_type"], e.get("prompt", e.get("response")), e.get("outcome")) for e in entries
    ]


@pytest.fixture(params=["function_calling", "react"])
def agent(request, monkeypatch):
    """Each agent class, without its constructor (no model, MCP servers or MEMORY.md):
    only run() itself, with the turn replaced."""
    from patchpal.agent.function_calling import PatchPalAgent
    from patchpal.agent.react import ReActAgent

    cls = PatchPalAgent if request.param == "function_calling" else ReActAgent
    agent = object.__new__(cls)
    agent.turns = []
    monkeypatch.setattr(
        cls, "_run", lambda self, msg, *args: self.turns.append(msg) or f"answer to {msg}"
    )
    return agent


def test_agent_run_logs_prompt_and_response(audit_log, agent):
    """agent.run() logs them itself, so Python SDK use (and anything built on it, like
    patchpal-claw) gets the same record as the CLI, from either agent type."""
    assert agent.run("Hello") == "answer to Hello" and agent.turns == ["Hello"]
    assert _events(audit_log) == [
        ("USER_PROMPT", "Hello", None),
        ("AGENT_RESPONSE", "answer to Hello", "success"),
    ]
    agent.run("Execute this skill:\n\n<long text>", audit_prompt="/commit fast")
    assert _events(audit_log)[2] == ("USER_PROMPT", "/commit fast", None)
    [result] = audit.verify_audit_log(audit_log)
    assert result["status"] in ("ok", "incomplete")  # the chain holds; the session is open


def test_audit_prompt_replaces_the_logged_prompt(audit_log):
    """The CLI logs "/skill args" as typed, not the expanded skill instructions."""
    audit.audited_run(lambda: "done", "Execute this skill:\n\n<long text>", "/commit fast")
    assert _events(audit_log)[0] == ("USER_PROMPT", "/commit fast", None)


def test_failed_run_logs_the_error_and_reraises(audit_log):
    def boom():
        raise RuntimeError("model down")

    with pytest.raises(RuntimeError, match="model down"):
        audit.audited_run(boom, "Hello")
    assert _events(audit_log) == [
        ("USER_PROMPT", "Hello", None),
        ("AGENT_RESPONSE", "Error: model down", "error"),
    ]


def test_structured_output_is_logged_as_json(audit_log):
    from pydantic import BaseModel

    class Answer(BaseModel):
        value: int

    assert audit.audited_run(lambda: Answer(value=8), "5+3?") == Answer(value=8)
    assert _events(audit_log)[1] == ("AGENT_RESPONSE", '{"value":8}', "success")
