"""Tests for converting tool blocks to text before compaction calls (no tools= sent)."""

import os

# Disable MCP tools and streaming for tests (must be set before importing patchpal modules)
os.environ["PATCHPAL_ENABLE_MCP"] = "false"
os.environ["PATCHPAL_STREAM_OUTPUT"] = "false"

import copy
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from litellm.types.utils import ChatCompletionMessageToolCall, Function


def _convert(messages):
    # Import here: other test files delete patchpal modules from sys.modules
    from patchpal.agent.function_calling import _tool_blocks_to_text

    return _tool_blocks_to_text(messages)


def _litellm_call(call_id, name, args):
    """Tool call as stored in self.messages: the LiteLLM object from the response."""
    return ChatCompletionMessageToolCall(
        id=call_id, type="function", function=Function(name=name, arguments=args)
    )


def _dict_call(call_id, name, args):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}


def _has_tool_blocks(messages):
    return any(
        m.get("role") == "tool" or m.get("tool_calls") or "tool_call_id" in m for m in messages
    )


@pytest.mark.parametrize("make_call", [_litellm_call, _dict_call])
def test_tool_call_and_result_become_text(make_call):
    messages = [
        {"role": "user", "content": "What is 2 + 3?"},
        {
            "role": "assistant",
            "content": "I'll add them.",
            "tool_calls": [make_call("c1", "add", '{"x": 2, "y": 3}')],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "add", "content": "5"},
        {"role": "assistant", "content": "2 + 3 = 5"},
    ]
    assert _convert(messages) == [
        {"role": "user", "content": "What is 2 + 3?"},
        {"role": "assistant", "content": 'I\'ll add them.\n[Tool call] add({"x": 2, "y": 3})'},
        {"role": "user", "content": "[Tool result: add]\n5"},
        {"role": "assistant", "content": "2 + 3 = 5"},
    ]


def test_multiple_results_merge_into_one_user_message():
    messages = [
        {"role": "user", "content": "Read both files"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                _litellm_call("c1", "read_file", '{"path": "a.py"}'),
                _litellm_call("c2", "read_file", '{"path": "b.py"}'),
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "read_file", "content": "A"},
        {"role": "tool", "tool_call_id": "c2", "name": "read_file", "content": "B"},
        {"role": "assistant", "content": "Done."},
    ]
    result = _convert(messages)
    assert [m["role"] for m in result] == ["user", "assistant", "user", "assistant"]
    # Empty assistant text: only the tool call lines
    assert result[1]["content"] == (
        '[Tool call] read_file({"path": "a.py"})\n[Tool call] read_file({"path": "b.py"})'
    )
    assert result[2]["content"] == "[Tool result: read_file]\nA\n\n[Tool result: read_file]\nB"


def test_mid_turn_compaction_prompt_merges_with_last_result():
    """Compaction can run right after tool results; the appended prompt must not make
    two user messages in a row."""
    from patchpal.context import ContextManager

    prompt = {"role": "user", "content": ContextManager.COMPACTION_PROMPT}
    messages = [
        {"role": "user", "content": "List files"},
        {"role": "assistant", "content": None, "tool_calls": [_dict_call("c1", "run_shell", "{}")]},
        {"role": "tool", "tool_call_id": "c1", "name": "run_shell", "content": "a b c"},
        prompt,
    ]
    result = _convert(messages)
    assert [m["role"] for m in result] == ["user", "assistant", "user"]
    assert result[2]["content"] == f"[Tool result: run_shell]\na b c\n\n{prompt['content']}"
    assert not _has_tool_blocks(result)


def test_image_tool_result_keeps_text_and_drops_image():
    messages = [
        {"role": "user", "content": "Look at the chart"},
        {"role": "assistant", "content": "", "tool_calls": [_dict_call("c1", "read_file", "{}")]},
        {
            "role": "tool",
            "tool_call_id": "c1",
            "name": "read_file",
            "content": [
                {"type": "text", "text": "Image loaded successfully"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ],
        },
    ]
    result = _convert(messages)
    assert result[2] == {
        "role": "user",
        "content": "[Tool result: read_file]\nImage loaded successfully\n[non-text content omitted]",
    }
    assert "base64" not in str(result)


def test_messages_without_tools_pass_through_unchanged():
    image_msg = {
        "role": "user",
        "content": [
            {"type": "text", "text": "Here are the image(s) from the tool result:"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ],
    }
    messages = [
        {"role": "user", "content": "hi", "metadata": {"is_memory": True}},
        {"role": "assistant", "content": "hello", "reasoning_content": "thinking"},
        image_msg,
        {"role": "user", "content": "another"},
        {"role": "assistant", "content": "ok", "tool_calls": None},
    ]
    result = _convert(messages)
    assert result == messages
    # Unchanged messages are the same objects; user/user without tools isn't merged
    assert all(a is b for a, b in zip(result, messages))


def test_input_is_not_modified():
    messages = [
        {"role": "user", "content": "q"},
        {
            "role": "assistant",
            "content": "x",
            "tool_calls": [_litellm_call("c1", "add", "{}")],
            "reasoning_content": "r",
        },
        {"role": "tool", "tool_call_id": "c1", "name": "add", "content": "1"},
        {"role": "tool", "tool_call_id": "c2", "name": "add", "content": "2"},
    ]
    before = copy.deepcopy(messages)
    _convert(messages)
    assert messages == before


def test_converted_messages_drop_tool_fields_and_extras():
    messages = [
        {
            "role": "assistant",
            "content": "x",
            "tool_calls": [_litellm_call("c1", "add", "{}")],
            "reasoning_content": "r",
            "thinking_blocks": [{"type": "thinking", "thinking": "t"}],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "add", "content": "1"},
    ]
    result = _convert(messages)
    assert result == [
        {"role": "assistant", "content": "x\n[Tool call] add({})"},
        {"role": "user", "content": "[Tool result: add]\n1"},
    ]


@pytest.mark.parametrize(
    "call",
    [
        {"id": "c1"},  # no function
        {"id": "c1", "function": {"name": None, "arguments": None}},
        SimpleNamespace(id="c1", function=SimpleNamespace(name="ls", arguments=None)),
    ],
)
def test_malformed_tool_calls_do_not_raise(call):
    result = _convert([{"role": "assistant", "content": "", "tool_calls": [call]}])
    assert result[0]["role"] == "assistant"
    assert result[0]["content"].startswith("[Tool call] ")


def test_tool_result_with_empty_or_missing_content():
    result = _convert(
        [
            {"role": "tool", "tool_call_id": "c1", "name": "add", "content": ""},
            {"role": "tool", "tool_call_id": "c2", "content": None},
        ]
    )
    assert result == [{"role": "user", "content": "[Tool result: add]\n\n[Tool result: tool]"}]


# --- What actually reaches litellm.completion ---


@pytest.fixture
def agent(tmp_path, monkeypatch):
    from patchpal.agent import PatchPalAgent, create_agent

    monkeypatch.setattr("patchpal.tools.common.MEMORY_FILE", tmp_path / "none" / "MEMORY.md")
    monkeypatch.setattr(PatchPalAgent, "_load_project_memory", lambda self: None)
    monkeypatch.setattr("patchpal.tools.mcp.load_mcp_tools", lambda config_path=None: ([], {}))
    return create_agent(model_id="anthropic/claude-sonnet-4-5")


def _summary_response():
    response = MagicMock()
    response.choices = [MagicMock()]
    response.choices[0].message.content = "Summary."
    response.usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5)
    return response


def _history_with_tools():
    history = []
    for i in range(4):
        history += [
            {"role": "user", "content": f"question {i}"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [_litellm_call(f"c{i}", "add", '{"x": 1, "y": 1}')],
            },
            {"role": "tool", "tool_call_id": f"c{i}", "name": "add", "content": "2"},
            {"role": "assistant", "content": f"answer {i}"},
        ]
    return history


def test_compaction_request_has_no_tool_blocks(agent):
    agent.messages = _history_with_tools()
    history_before = copy.deepcopy(agent.messages)

    with (
        patch("litellm.completion", return_value=_summary_response()) as completion,
        patch("litellm.completion_cost", return_value=0.0),
    ):
        agent._perform_auto_compaction()

    sent = completion.call_args.kwargs["messages"]
    assert "tools" not in completion.call_args.kwargs
    assert not _has_tool_blocks(sent)
    assert sent[0]["role"] == "system"
    # Roles alternate after the system prompt
    roles = [m["role"] for m in sent[1:]]
    assert all(a != b for a, b in zip(roles, roles[1:]))
    # Tool content reached the summary request as text
    joined = "\n".join(str(m["content"]) for m in sent)
    assert '[Tool call] add({"x": 1, "y": 1})' in joined
    assert "[Tool result: add]\n2" in joined
    # The compaction prompt is last (prompt caching may turn its content into a block list)
    assert sent[-1]["role"] == "user"
    assert "You are summarizing" in str(sent[-1]["content"])
    # The agent's own history still keeps structured tool calls (kept turns are unchanged)
    kept = [m for m in agent.messages if m.get("tool_calls")]
    assert kept and all(m in history_before for m in kept)


def test_tiny_handoff_request_has_no_tool_blocks(tmp_path, monkeypatch):
    from patchpal.agent import PatchPalAgent, create_tiny_agent

    monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "8192")
    monkeypatch.setattr("patchpal.tools.common.PATCHPAL_DIR", tmp_path)
    monkeypatch.setattr("patchpal.tools.common.MEMORY_FILE", tmp_path / "none" / "MEMORY.md")
    monkeypatch.setattr(PatchPalAgent, "_load_project_memory", lambda self: None)
    monkeypatch.setattr("patchpal.tools.mcp.load_mcp_tools", lambda config_path=None: ([], {}))
    agent = create_tiny_agent(model_id="anthropic/claude-sonnet-4-5")
    agent.messages = _history_with_tools()[:-1] + [
        {"role": "user", "content": "now add again"},
        {"role": "assistant", "content": "", "tool_calls": [_litellm_call("c9", "add", "{}")]},
        {"role": "tool", "tool_call_id": "c9", "name": "add", "content": "2"},
    ]

    with (
        patch("litellm.completion", return_value=_summary_response()) as completion,
        patch("litellm.completion_cost", return_value=0.0),
    ):
        agent._perform_handoff_compaction()

    sent = completion.call_args.kwargs["messages"]
    assert not _has_tool_blocks(sent)
    roles = [m["role"] for m in sent[1:]]
    assert all(a != b for a, b in zip(roles, roles[1:]))
