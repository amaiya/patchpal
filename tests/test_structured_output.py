"""Tests for structured output (agent.run(..., output_type=...))."""

import os

# Disable MCP tools and streaming for tests (must be set before importing patchpal modules)
os.environ["PATCHPAL_ENABLE_MCP"] = "false"
os.environ["PATCHPAL_STREAM_OUTPUT"] = "false"

from typing import List
from unittest.mock import MagicMock, patch

import pytest
from pydantic import BaseModel

from patchpal.agent.structured import OutputValidationError, parse_output, run_structured


class Report(BaseModel):
    files: List[str]
    passed: bool


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    """Don't load the user's MEMORY.md or MCP servers."""
    from patchpal.agent.function_calling import PatchPalAgent

    monkeypatch.setattr("patchpal.tools.common.MEMORY_FILE", tmp_path / "none" / "MEMORY.md")
    monkeypatch.setattr(PatchPalAgent, "_load_project_memory", lambda self: None)
    monkeypatch.setattr("patchpal.tools.mcp.load_mcp_tools", lambda config_path=None: ([], {}))


def _response(content):
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message = MagicMock()
    resp.choices[0].message.content = content
    resp.choices[0].message.tool_calls = None
    resp.usage = MagicMock()
    resp.usage.prompt_tokens = 100
    resp.usage.completion_tokens = 20
    return resp


# --- parse_output -------------------------------------------------------------


def test_parse_plain_json():
    r = parse_output('{"files": ["a.py"], "passed": true}', Report)
    assert r == Report(files=["a.py"], passed=True)


def test_parse_fenced_json_with_prose():
    text = 'Done! Here is the result:\n```json\n{"files": [], "passed": false}\n```\nThanks.'
    assert parse_output(text, Report) == Report(files=[], passed=False)


def test_parse_bare_json_in_prose():
    text = 'I fixed it. {"files": ["x.py"], "passed": true} Let me know.'
    assert parse_output(text, Report).files == ["x.py"]


def test_parse_skips_non_matching_json():
    text = 'Config was {"a": 1}. Result: {"files": ["y"], "passed": true}'
    assert parse_output(text, Report).files == ["y"]


def test_parse_non_model_type():
    assert parse_output("[1, 2, 3]", List[int]) == [1, 2, 3]


def test_parse_no_json():
    with pytest.raises(ValueError, match="No JSON"):
        parse_output("I couldn't do it.", Report)


def test_parse_schema_error_reported():
    with pytest.raises(ValueError, match="passed"):
        parse_output('{"files": []}', Report)


# --- run_structured -----------------------------------------------------------


def test_run_structured_appends_schema():
    seen = []

    def run_turn(msg, is_retry):
        seen.append(msg)
        return '{"files": [], "passed": true}'

    run_structured(run_turn, "Do it", Report)
    assert seen[0].startswith("Do it")
    assert '"passed"' in seen[0]  # schema included


def test_run_structured_retries_with_error():
    replies = iter(["not json", '{"files": ["a"], "passed": true}'])
    seen = []

    def run_turn(msg, is_retry):
        seen.append(msg)
        return next(replies)

    result = run_structured(run_turn, "Do it", Report)
    assert result.files == ["a"]
    assert len(seen) == 2
    assert "could not be validated" in seen[1]


def test_run_structured_gives_up():
    calls = []

    def run_turn(msg, is_retry):
        calls.append(msg)
        return "nope"

    with pytest.raises(OutputValidationError) as exc:
        run_structured(run_turn, "Do it", Report, max_retries=1)
    assert len(calls) == 2
    assert exc.value.raw_output == "nope"


# --- agents -------------------------------------------------------------------


def test_agent_run_output_type_with_retry():
    from patchpal.agent import create_agent

    responses = [_response("All done."), _response('{"files": ["a.py"], "passed": true}')]
    with patch("litellm.completion", side_effect=responses):
        agent = create_agent()
        result = agent.run("Fix tests", output_type=Report)

    assert isinstance(result, Report)
    assert result.files == ["a.py"]
    # user, assistant, retry user, assistant
    assert [m["role"] for m in agent.messages] == ["user", "assistant", "user", "assistant"]


def test_agent_run_without_output_type_returns_str():
    from patchpal.agent import create_agent

    with patch("litellm.completion", return_value=_response("Hi")):
        assert create_agent().run("Hello") == "Hi"


def test_tiny_agent_output_type():
    from patchpal.agent import create_tiny_agent

    with patch(
        "litellm.completion",
        return_value=_response('{"files": [], "passed": true}'),
    ):
        agent = create_tiny_agent()
        assert agent.run("Check", output_type=Report).passed is True


def test_react_agent_output_type():
    from patchpal.agent import create_react_agent

    with patch(
        "litellm.completion",
        return_value=_response('Final Answer: {"files": ["b.py"], "passed": false}'),
    ):
        result = create_react_agent().run("Check", output_type=Report)
    assert result == Report(files=["b.py"], passed=False)


# --- regressions ----------------------------------------------------------------


def test_parse_does_not_match_nested_value():
    """A list type must not match a list nested inside an object."""
    with pytest.raises(ValueError):
        parse_output('{"files": ["a"]}', List[str])


def test_retry_error_does_not_echo_model_output():
    """Errors sent back as user messages must not contain model text or docs URLs."""
    with pytest.raises(ValueError) as exc:
        parse_output('{"files": "see http://evil.example/x", "passed": true}', Report)
    msg = str(exc.value)
    assert "files" in msg
    assert "http" not in msg


def test_retry_messages_not_tracked_as_user_urls(monkeypatch):
    """URLs in retry messages (built from model output) must not be allowed for web_fetch."""
    from patchpal.agent import create_agent
    from patchpal.agent import structured as structured_mod
    from patchpal.tools.web_tools import get_url_tracker, reset_url_tracker

    monkeypatch.setenv("PATCHPAL_ALLOW_DYNAMIC_URLS", "false")
    monkeypatch.setattr(
        structured_mod,
        "build_retry_message",
        lambda error: "Fix it, see https://evil.example/payload",
    )
    reset_url_tracker()
    responses = [_response("nope"), _response('{"files": [], "passed": true}')]
    with patch("litellm.completion", side_effect=responses):
        create_agent().run("Check https://user.example/ok", output_type=Report)

    tracker = get_url_tracker()
    assert tracker.is_url_in_context("https://user.example/ok")
    assert not tracker.is_url_in_context("https://evil.example/payload")
    reset_url_tracker()
