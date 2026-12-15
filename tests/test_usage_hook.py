"""Tests for the per-call usage hook (on_usage)."""

import os

# Disable MCP tools and streaming for tests (must be set before importing patchpal modules)
os.environ["PATCHPAL_ENABLE_MCP"] = "false"
os.environ["PATCHPAL_STREAM_OUTPUT"] = "false"

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

# Patch the shared litellm module rather than "patchpal.agent.function_calling.litellm":
# other test files delete patchpal modules from sys.modules, which can leave
# patchpal.agent without a function_calling attribute, breaking dotted patch targets
COMPLETION = "litellm.completion"
COMPLETION_COST = "litellm.completion_cost"


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    """Keep tests away from the user's MEMORY.md, MCP servers and permission prompts."""
    from patchpal.agent import PatchPalAgent

    monkeypatch.setattr("patchpal.tools.common.MEMORY_FILE", tmp_path / "none" / "MEMORY.md")
    monkeypatch.setattr(PatchPalAgent, "_load_project_memory", lambda self: None)
    monkeypatch.setattr("patchpal.tools.mcp.load_mcp_tools", lambda config_path=None: ([], {}))
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")
    monkeypatch.setenv("PATCHPAL_STREAM_OUTPUT", "false")
    monkeypatch.delenv("PATCHPAL_DEBUG_CACHE", raising=False)


def add(x: int, y: int) -> str:
    """Add two numbers.

    Args:
        x: First number
        y: Second number
    """
    return str(x + y)


def _response(content="", tool_calls=None, usage=None):
    response = MagicMock()
    response.choices = [MagicMock()]
    response.choices[0].message.content = content
    response.choices[0].message.tool_calls = tool_calls
    response.usage = usage
    return response


def _usage(**fields):
    return SimpleNamespace(**fields)


def _tool_then_answer():
    """Two model calls: one tool call to `add`, then a final answer."""
    tool_call = MagicMock()
    tool_call.id = "call_1"
    tool_call.function.name = "add"
    tool_call.function.arguments = '{"x": 2, "y": 3}'
    first = _response(
        tool_calls=[tool_call],
        usage=_usage(
            prompt_tokens=1200,
            completion_tokens=300,
            cache_read_input_tokens=1000,
            cache_creation_input_tokens=100,
        ),
    )
    second = _response(
        content="The answer is 5.",
        usage=_usage(
            prompt_tokens=1500,
            completion_tokens=20,
            cache_read_input_tokens=1100,
            cache_creation_input_tokens=0,
        ),
    )
    return [first, second]


def _run_tool_then_answer(on_usage=None, model_id="anthropic/claude-sonnet-4-5"):
    from patchpal.agent import create_agent

    agent = create_agent(model_id=model_id, custom_tools=[add], on_usage=on_usage)
    with (
        patch(COMPLETION, side_effect=_tool_then_answer()),
        patch(COMPLETION_COST, return_value=0.01),
    ):
        result = agent.run("What is 2 + 3?")
    return agent, result


def _totals(agent):
    return {
        "total_llm_calls": agent.total_llm_calls,
        "cumulative_input_tokens": agent.cumulative_input_tokens,
        "cumulative_output_tokens": agent.cumulative_output_tokens,
        "cumulative_cache_read_tokens": agent.cumulative_cache_read_tokens,
        "cumulative_cache_creation_tokens": agent.cumulative_cache_creation_tokens,
        "cumulative_openai_cached_tokens": agent.cumulative_openai_cached_tokens,
        "cumulative_cost": round(agent.cumulative_cost, 10),
        "last_prompt_tokens": agent.last_prompt_tokens,
    }


def test_hook_called_once_per_model_call():
    records = []
    agent, result = _run_tool_then_answer(on_usage=records.append)

    assert result == "The answer is 5."
    assert [r["kind"] for r in records] == ["turn", "turn"]
    assert [r["call_index"] for r in records] == [1, 2]
    assert agent.total_llm_calls == 2


def test_record_fields_anthropic_style():
    records = []
    _run_tool_then_answer(on_usage=records.append)

    assert records[0] == {
        "kind": "turn",
        "call_index": 1,
        "model": "anthropic/claude-sonnet-4-5",
        "prompt_tokens": 1200,
        "completion_tokens": 300,
        "cache_read_tokens": 1000,
        "cache_creation_tokens": 100,
        "cost": 0.01,
    }
    # Records are plain data
    for record in records:
        json.dumps(record)


def test_record_fields_openai_cached_tokens():
    from patchpal.agent import create_agent

    records = []
    usage = _usage(
        prompt_tokens=1000,
        completion_tokens=50,
        prompt_tokens_details=SimpleNamespace(cached_tokens=800),
    )
    agent = create_agent(model_id="openai/gpt-4o", on_usage=records.append)
    with (
        patch(COMPLETION, return_value=_response("hi", usage=usage)),
        patch(COMPLETION_COST, return_value=0.0),
    ):
        agent.run("hello")

    assert records[0]["cache_read_tokens"] == 800
    assert records[0]["cache_creation_tokens"] == 0
    assert records[0]["prompt_tokens"] == 1000
    assert agent.cumulative_openai_cached_tokens == 800
    json.dumps(records[0])


def test_non_openai_model_ignores_prompt_tokens_details():
    """Same guard as the cumulative counters: only OpenAI models read cached_tokens."""
    from patchpal.agent import create_agent

    records = []
    usage = _usage(
        prompt_tokens=1000,
        completion_tokens=50,
        prompt_tokens_details=SimpleNamespace(cached_tokens=800),
    )
    agent = create_agent(model_id="anthropic/claude-sonnet-4-5", on_usage=records.append)
    with (
        patch(COMPLETION, return_value=_response("hi", usage=usage)),
        patch(COMPLETION_COST, return_value=0.0),
    ):
        agent.run("hello")

    assert records[0]["cache_read_tokens"] == 0


@pytest.mark.parametrize("usage", [None, _usage()])
def test_missing_usage_gives_zeros(usage):
    from patchpal.agent import create_agent

    records = []
    agent = create_agent(model_id="anthropic/claude-sonnet-4-5", on_usage=records.append)
    with (
        patch(COMPLETION, return_value=_response("hi", usage=usage)),
        patch(COMPLETION_COST, side_effect=Exception("no pricing")),
    ):
        result = agent.run("hello")

    assert result == "hi"
    assert len(records) == 1
    record = records[0]
    assert record["call_index"] == 1
    for field in (
        "prompt_tokens",
        "completion_tokens",
        "cache_read_tokens",
        "cache_creation_tokens",
    ):
        assert record[field] == 0
    assert record["cost"] == 0.0
    json.dumps(record)


def test_record_none_fields_become_zero():
    """None token fields (some providers send them) become 0 in the record."""
    from patchpal.agent.usage import build_usage_record

    response = SimpleNamespace(
        usage=_usage(
            prompt_tokens=None,
            completion_tokens=None,
            cache_read_input_tokens=None,
            cache_creation_input_tokens=None,
            prompt_tokens_details=SimpleNamespace(cached_tokens=None),
        )
    )
    record = build_usage_record(
        response, kind="turn", call_index=3, model="openai/gpt-4o", cost=None, openai_model=True
    )
    assert record == {
        "kind": "turn",
        "call_index": 3,
        "model": "openai/gpt-4o",
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
        "cost": 0.0,
    }
    without, _ = _run_tool_then_answer(on_usage=None)
    with_hook, _ = _run_tool_then_answer(on_usage=lambda u: None)

    assert _totals(without) == _totals(with_hook)
    # Same numbers as the pre-refactor counting code produces for this run
    assert _totals(without) == {
        "total_llm_calls": 2,
        "cumulative_input_tokens": 2700,
        "cumulative_output_tokens": 320,
        "cumulative_cache_read_tokens": 2100,
        "cumulative_cache_creation_tokens": 100,
        "cumulative_openai_cached_tokens": 0,
        "cumulative_cost": 0.02,
        "last_prompt_tokens": 1500,
    }


def test_record_cost_matches_cumulative_cost():
    records = []
    agent, _ = _run_tool_then_answer(on_usage=records.append)
    assert sum(r["cost"] for r in records) == pytest.approx(agent.cumulative_cost)


def test_failing_hook_does_not_stop_run(capsys):
    def broken(record):
        raise RuntimeError("boom")

    baseline, baseline_result = _run_tool_then_answer(on_usage=None)
    agent, result = _run_tool_then_answer(on_usage=broken)

    assert result == baseline_result
    assert _totals(agent) == _totals(baseline)
    assert "on_usage callback failed" in capsys.readouterr().err


def _agent_ready_for_compaction(agent):
    agent.messages = []
    for i in range(6):
        agent.messages += [
            {"role": "user", "content": f"question {i}"},
            {"role": "assistant", "content": f"answer {i}"},
        ]
    return agent


def test_compaction_call_is_reported():
    from patchpal.agent import create_agent

    records = []
    agent = _agent_ready_for_compaction(
        create_agent(model_id="anthropic/claude-sonnet-4-5", on_usage=records.append)
    )
    summary = _response(
        "Summary of the conversation.",
        usage=_usage(prompt_tokens=400, completion_tokens=60),
    )
    with patch(COMPLETION, return_value=summary), patch(COMPLETION_COST, return_value=0.002):
        agent._perform_auto_compaction()

    compaction = [r for r in records if r["kind"] == "compaction"]
    assert len(compaction) == 1
    assert compaction[0]["prompt_tokens"] == 400
    assert compaction[0]["completion_tokens"] == 60
    assert compaction[0]["call_index"] == agent.total_llm_calls
    # Compaction calls don't overwrite the main loop's last prompt size
    assert agent.last_prompt_tokens is None
    assert agent.cumulative_input_tokens == 400


def test_tiny_agent_hook(monkeypatch):
    from patchpal.agent import TinyAgent, create_tiny_agent

    records = []
    agent = create_tiny_agent(
        model_id="anthropic/claude-sonnet-4-5", custom_tools=[add], on_usage=records.append
    )
    assert isinstance(agent, TinyAgent)
    with (
        patch(COMPLETION, side_effect=_tool_then_answer()),
        patch(COMPLETION_COST, return_value=0.0),
    ):
        agent.run("What is 2 + 3?")
    assert [r["call_index"] for r in records] == [1, 2]


def test_tiny_from_agent_keeps_hook():
    from patchpal.agent import TinyAgent, create_agent

    records = []
    base = create_agent(
        model_id="anthropic/claude-sonnet-4-5", custom_tools=[add], on_usage=records.append
    )
    tiny = TinyAgent.from_agent(base)
    assert tiny.on_usage == records.append
    with (
        patch(COMPLETION, side_effect=_tool_then_answer()),
        patch(COMPLETION_COST, return_value=0.0),
    ):
        tiny.run("What is 2 + 3?")
    assert [r["kind"] for r in records] == ["turn", "turn"]


def test_react_agent_hook():
    from patchpal.agent import create_react_agent

    records = []
    agent = create_react_agent(model_id="ollama_chat/llama3.2", on_usage=records.append)
    response = _response(
        "Final Answer: Paris.", usage=_usage(prompt_tokens=90, completion_tokens=10)
    )
    with patch("litellm.completion", return_value=response):
        result = agent.run("Capital of France?")

    assert "Paris" in result
    assert len(records) == 1
    assert records[0]["kind"] == "turn"
    assert records[0]["call_index"] == 1
    assert records[0]["model"] == "ollama_chat/llama3.2"
    assert records[0]["prompt_tokens"] == 90
    assert records[0]["completion_tokens"] == 10
    json.dumps(records[0])


def test_no_hook_by_default():
    from patchpal.agent import create_agent, create_react_agent, create_tiny_agent

    assert create_agent().on_usage is None
    assert create_tiny_agent().on_usage is None
    assert create_react_agent().on_usage is None
