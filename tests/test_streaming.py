"""Tests for streaming functionality."""

import os
import time

from patchpal.cli.streaming import StreamRenderer, stream_completion


def test_stream_renderer_imports():
    """Test that streaming module can be imported."""
    # If we got here, imports worked
    assert StreamRenderer is not None
    assert stream_completion is not None


def _fast_renderer(**kwargs):
    """A renderer that draws a frame every 10 ms, so short sleeps cover several frames."""
    renderer = StreamRenderer(**kwargs)
    renderer.UPDATE_INTERVAL = 0.01
    return renderer


def test_stream_renderer_basic():
    """Test basic StreamRenderer functionality."""
    renderer = _fast_renderer(show_tokens=True, show_interrupt_hint=True)

    # Should not be running initially
    assert not renderer._running

    # Start renderer
    renderer.start()
    assert renderer._running
    time.sleep(0.03)  # Let it run briefly

    # Update with tokens
    renderer.update_tokens(25)
    assert renderer._token_count == 25
    time.sleep(0.03)

    # Stop renderer
    renderer.stop()
    assert not renderer._running


def test_stream_renderer_stop_does_not_wait_for_next_frame():
    """stop() wakes the spinner thread instead of waiting out its frame interval."""
    renderer = StreamRenderer()
    renderer.UPDATE_INTERVAL = 5.0
    renderer.start()
    time.sleep(0.02)  # the thread is now waiting for its next frame
    started = time.monotonic()
    renderer.stop()
    assert time.monotonic() - started < 1.0
    assert renderer._thread is None


def test_stream_renderer_token_updates():
    """Test that token updates work correctly."""
    renderer = _fast_renderer(show_tokens=True)
    renderer.start()

    # Update tokens progressively
    for i in [10, 20, 30, 40, 50]:
        renderer.update_tokens(i)
        assert renderer._token_count == i
        time.sleep(0.01)

    renderer.stop(show_summary=False)


def test_stream_renderer_no_tokens():
    """Test renderer without token display."""
    renderer = _fast_renderer(show_tokens=False, show_interrupt_hint=False)
    renderer.start()
    time.sleep(0.03)
    renderer.stop(show_summary=False)
    # Should complete without errors


def test_stream_renderer_first_token_time():
    """Test that first token time is recorded."""
    renderer = _fast_renderer()
    renderer.start()

    # Initially no first token time
    assert renderer._first_token_time is None

    # Update with tokens
    renderer.update_tokens(1)
    assert renderer._first_token_time is not None
    first_time = renderer._first_token_time

    # Subsequent updates don't change first token time
    time.sleep(0.02)
    renderer.update_tokens(10)
    assert renderer._first_token_time == first_time

    renderer.stop()


def test_stream_renderer_double_start():
    """Test that double start is safe."""
    renderer = StreamRenderer()
    renderer.start()
    assert renderer._running

    # Starting again should be safe
    renderer.start()
    assert renderer._running

    renderer.stop()


def test_stream_renderer_double_stop():
    """Test that double stop is safe."""
    renderer = StreamRenderer()
    renderer.start()
    renderer.stop()
    assert not renderer._running

    # Stopping again should be safe
    renderer.stop()
    assert not renderer._running


def test_agent_has_streaming_integration():
    """Test that agent module has streaming integration."""
    import patchpal.agent.function_calling as agent_module

    # Check that stream_completion is imported in agent module
    assert hasattr(agent_module, "stream_completion")


def test_streaming_env_toggle_enabled_by_default():
    """Test that streaming is enabled by default."""
    # Clear any existing env var
    old_val = os.environ.pop("PATCHPAL_STREAM_OUTPUT", None)

    try:
        # Default should be true
        enable_streaming = os.environ.get("PATCHPAL_STREAM_OUTPUT", "true").lower() == "true"
        assert enable_streaming is True
    finally:
        # Restore old value
        if old_val is not None:
            os.environ["PATCHPAL_STREAM_OUTPUT"] = old_val


def test_streaming_env_toggle_disabled():
    """Test that streaming can be disabled via environment variable."""
    old_val = os.environ.get("PATCHPAL_STREAM_OUTPUT")

    try:
        os.environ["PATCHPAL_STREAM_OUTPUT"] = "false"
        enable_streaming = os.environ.get("PATCHPAL_STREAM_OUTPUT", "true").lower() == "true"
        assert enable_streaming is False
    finally:
        # Restore old value
        if old_val is not None:
            os.environ["PATCHPAL_STREAM_OUTPUT"] = old_val
        else:
            os.environ.pop("PATCHPAL_STREAM_OUTPUT", None)


def test_streaming_env_toggle_case_insensitive():
    """Test that environment variable is case insensitive."""
    old_val = os.environ.get("PATCHPAL_STREAM_OUTPUT")

    try:
        # Test various cases
        for value in ["TRUE", "True", "true"]:
            os.environ["PATCHPAL_STREAM_OUTPUT"] = value
            enable_streaming = os.environ.get("PATCHPAL_STREAM_OUTPUT", "true").lower() == "true"
            assert enable_streaming is True, f"Failed for value: {value}"

        for value in ["FALSE", "False", "false", "0", "no"]:
            os.environ["PATCHPAL_STREAM_OUTPUT"] = value
            enable_streaming = os.environ.get("PATCHPAL_STREAM_OUTPUT", "true").lower() == "true"
            assert enable_streaming is False, f"Failed for value: {value}"
    finally:
        # Restore old value
        if old_val is not None:
            os.environ["PATCHPAL_STREAM_OUTPUT"] = old_val
        else:
            os.environ.pop("PATCHPAL_STREAM_OUTPUT", None)


def test_stream_renderer_configuration():
    """Test StreamRenderer configuration constants."""
    assert StreamRenderer.UPDATE_INTERVAL == 0.15
    assert StreamRenderer.TOKEN_DISPLAY_THRESHOLD == 20
    assert StreamRenderer.SLOW_RESPONSE_THRESHOLD == 5.0
    assert len(StreamRenderer.SPINNER_FRAMES) == 10


# ---------------------------------------------------------------------------
# Tool call accumulation across streamed chunks. LiteLLM normalizes every provider
# to OpenAI-style chunks, but providers differ in how a tool call is split up.
# ---------------------------------------------------------------------------


def _chunk(tool_calls=None, content=None):
    """Build a LiteLLM-style streaming chunk with the given tool call deltas."""
    from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices

    return ModelResponseStream(
        choices=[StreamingChoices(index=0, delta=Delta(content=content, tool_calls=tool_calls))]
    )


def _tc(index, id=None, name=None, arguments=None):
    return {
        "index": index,
        "id": id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _stream(chunks):
    """Run chunks through stream_completion()'s streaming path and return the tool calls."""

    def completion_call(stream):
        # stream_completion falls back to a blocking call if streaming raises; fail
        # loudly instead so a broken accumulator can't pass by falling back
        assert stream, "fell back to non-streaming"
        return iter(chunks)

    response = stream_completion(completion_call, show_progress=True)
    calls = response.choices[0].message.tool_calls or []
    return [(c.id, c.function.name, c.function.arguments) for c in calls]


def test_stream_tool_calls_anthropic_style():
    """Anthropic (via LiteLLM): id + name on the first chunk, then argument pieces
    with id=None; each call has its own index."""
    calls = _stream(
        [
            _chunk([_tc(0, "toolu_1", "read_file", "")]),
            _chunk([_tc(0, None, None, '{"path": ')]),
            _chunk([_tc(0, None, None, '"a.md"}')]),
            _chunk([_tc(1, "toolu_2", "read_file", "")]),
            _chunk([_tc(1, None, None, '{"path": "b.md"}')]),
        ]
    )
    assert calls == [
        ("toolu_1", "read_file", '{"path": "a.md"}'),
        ("toolu_2", "read_file", '{"path": "b.md"}'),
    ]


def test_stream_tool_calls_openai_style():
    """OpenAI / vLLM: one call's arguments split across chunks with the same index."""
    calls = _stream(
        [
            _chunk([_tc(0, "call_1", "run_shell", '{"cmd"')]),
            _chunk([_tc(0, None, None, ': "ls')]),
            _chunk([_tc(0, None, None, ' -la"}')]),
        ]
    )
    assert calls == [("call_1", "run_shell", '{"cmd": "ls -la"}')]


def test_stream_tool_calls_same_id_repeated():
    """A provider that repeats the same id on every chunk of one call still yields one call."""
    calls = _stream(
        [
            _chunk([_tc(0, "call_1", "read_file", '{"path": ')]),
            _chunk([_tc(0, "call_1", None, '"a.md"}')]),
        ]
    )
    assert calls == [("call_1", "read_file", '{"path": "a.md"}')]


def _reasoning_chunk(content=None, **reasoning):
    """Build a streaming chunk whose delta carries reasoning text (e.g., reasoning_content=...)."""
    from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices

    delta = Delta(content=content)
    for field, value in reasoning.items():
        setattr(delta, field, value)
    return ModelResponseStream(choices=[StreamingChoices(index=0, delta=delta)])


def _stream_message(chunks):
    """Run chunks through stream_completion()'s streaming path and return the message."""

    def completion_call(stream):
        assert stream, "fell back to non-streaming"
        return iter(chunks)

    return stream_completion(completion_call, show_progress=True).choices[0].message


def test_stream_keeps_reasoning_content():
    """Reasoning deltas are accumulated and attached to the rebuilt message.

    Regression: streaming kept only content and tool calls, so reasoning from models like
    gpt-oss (vLLM/llama.cpp) or Qwen3/LFM (Ollama) was dropped and never passed back.
    """
    message = _stream_message(
        [
            _reasoning_chunk(reasoning_content="I should "),
            _reasoning_chunk(reasoning_content="read the file."),
            _reasoning_chunk(content="Reading it now."),
        ]
    )
    assert message.reasoning_content == "I should read the file."
    assert message.content == "Reading it now."


def test_stream_keeps_reasoning_alternate_field_name():
    """Providers that stream reasoning under `reasoning` keep that field name."""
    message = _stream_message(
        [
            _reasoning_chunk(reasoning="step 1, "),
            _reasoning_chunk(reasoning="step 2"),
            _reasoning_chunk(content="done"),
        ]
    )
    assert getattr(message, "reasoning", None) == "step 1, step 2"


def test_stream_reasoning_not_duplicated_across_fields():
    """A provider that fills several reasoning fields with the same text isn't doubled."""
    message = _stream_message(
        [
            _reasoning_chunk(reasoning_content="think", reasoning="think"),
            _reasoning_chunk(reasoning_content=" more", reasoning=" more"),
        ]
    )
    assert message.reasoning_content == "think more"


def test_stream_no_reasoning_leaves_field_empty():
    """Without reasoning deltas, no reasoning text is attached."""
    message = _stream_message([_reasoning_chunk(content="hello")])
    assert not getattr(message, "reasoning_content", None)
    assert message.content == "hello"


def test_streamed_reasoning_is_captured_by_agent(monkeypatch):
    """End to end: reasoning streamed by the model ends up in the agent's message history."""
    import litellm

    from patchpal.agent.function_calling import PatchPalAgent

    monkeypatch.setenv("PATCHPAL_STREAM_OUTPUT", "true")

    def fake_completion(**kwargs):
        assert kwargs.get("stream"), "expected a streaming call"
        return iter(
            [
                _reasoning_chunk(reasoning_content="The user said hi; "),
                _reasoning_chunk(reasoning_content="reply briefly."),
                _reasoning_chunk(content="Hi!"),
            ]
        )

    monkeypatch.setattr(litellm, "completion", fake_completion)

    agent = PatchPalAgent(model_id="openai/test-model")
    agent.run("hi")

    assistant = [m for m in agent.messages if m.get("role") == "assistant"]
    assert assistant, "no assistant message recorded"
    assert any(
        "The user said hi; reply briefly." in str(m.get(f, ""))
        for m in assistant
        for f in ("reasoning_content", "reasoning", "reasoning_text")
    ), assistant


def test_stream_tool_calls_ollama_style_parallel_calls_not_merged():
    """Ollama (via LiteLLM): each complete call arrives in its own chunk, all with index 0
    but a new id. These must stay separate calls.

    Regression: with qwen3.5:4b, parallel read_file calls were merged into one invalid
    arguments string ('{"path": "a.md"}{"path": "b.md"}...'), so every read failed.
    """
    calls = _stream(
        [
            _chunk([_tc(0, "uuid-1", "read_file", '{"path": "docs/index.md"}')]),
            _chunk([_tc(0, "uuid-2", "read_file", '{"path": "docs/README.md"}')]),
            _chunk([_tc(0, "uuid-3", "read_file", '{"path": "docs/configuration.md"}')]),
        ]
    )
    assert calls == [
        ("uuid-1", "read_file", '{"path": "docs/index.md"}'),
        ("uuid-2", "read_file", '{"path": "docs/README.md"}'),
        ("uuid-3", "read_file", '{"path": "docs/configuration.md"}'),
    ]


def _stream_output(chunks, show_reasoning, capsys):
    """Stream chunks with show_reasoning and return (message, captured stdout)."""

    def completion_call(stream):
        assert stream, "fell back to non-streaming"
        return iter(chunks)

    response = stream_completion(completion_call, show_progress=True, show_reasoning=show_reasoning)
    return response.choices[0].message, capsys.readouterr().out


def test_show_reasoning_prints_reasoning_live(capsys):
    """With show_reasoning, reasoning text is printed (and still captured in full)."""
    message, out = _stream_output(
        [
            _reasoning_chunk(reasoning_content="\nI should "),
            _reasoning_chunk(reasoning_content="read the file."),
            _reasoning_chunk(content="Reading it now."),
        ],
        show_reasoning=True,
        capsys=capsys,
    )
    assert "💭" in out
    assert "I should " in out and "read the file." in out
    # The captured reasoning is unchanged (the leading newline is trimmed only on screen)
    assert message.reasoning_content == "\nI should read the file."
    assert message.content == "Reading it now."


def test_show_reasoning_ends_block_before_tool_call(capsys):
    """A tool call after reasoning ends the reasoning block with a newline."""
    message, out = _stream_output(
        [
            _reasoning_chunk(reasoning_content="Need to list files."),
            _chunk([_tc(0, "call_1", "run_shell", '{"cmd": "ls"}')]),
        ],
        show_reasoning=True,
        capsys=capsys,
    )
    assert "Need to list files.\033[0m\n" in out
    assert message.tool_calls[0].function.name == "run_shell"


def test_show_reasoning_ends_block_when_stream_ends(capsys):
    """Reasoning-only responses still end with a newline so the spinner can't erase it."""
    _, out = _stream_output(
        [_reasoning_chunk(reasoning_content="thinking only")],
        show_reasoning=True,
        capsys=capsys,
    )
    assert "thinking only\033[0m\n" in out


def test_show_reasoning_off_prints_nothing(capsys):
    """By default (show_reasoning=False), reasoning text isn't printed."""
    message, out = _stream_output(
        [_reasoning_chunk(reasoning_content="secret thoughts"), _reasoning_chunk(content="Hi")],
        show_reasoning=False,
        capsys=capsys,
    )
    assert "secret thoughts" not in out
    assert message.reasoning_content == "secret thoughts"


def test_show_reasoning_defaults_to_env(monkeypatch, capsys):
    """show_reasoning=None follows PATCHPAL_SHOW_REASONING."""
    monkeypatch.setenv("PATCHPAL_SHOW_REASONING", "true")
    _, out = _stream_output(
        [_reasoning_chunk(reasoning_content="visible")], show_reasoning=None, capsys=capsys
    )
    assert "visible" in out

    monkeypatch.setenv("PATCHPAL_SHOW_REASONING", "false")
    _, out = _stream_output(
        [_reasoning_chunk(reasoning_content="hidden")], show_reasoning=None, capsys=capsys
    )
    assert "hidden" not in out


def test_renderer_does_not_draw_while_paused(capsys):
    """While paused, the spinner thread doesn't draw over other output."""
    from patchpal.cli.streaming import StreamRenderer

    renderer = StreamRenderer()
    renderer._is_tty = True  # captured stdout isn't a terminal; draw as if it were
    renderer.pause()
    capsys.readouterr()
    renderer._render()
    assert "Generating" not in capsys.readouterr().out
    renderer.resume()
    renderer._render()
    assert "Generating" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Anthropic extended thinking: thinking blocks must survive streaming
# ---------------------------------------------------------------------------


def _anthropic_chunks(events):
    """Turn raw Anthropic stream events into chunks using LiteLLM's own parser, so the
    tests follow LiteLLM's real chunk format instead of a hand-written imitation."""
    from litellm.llms.anthropic.chat.handler import ModelResponseIterator

    parser = ModelResponseIterator(streaming_response=None, sync_stream=True)
    return [parser.chunk_parser(event) for event in events]


def _message_start():
    return {
        "type": "message_start",
        "message": {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-test",
            "content": [],
            "stop_reason": None,
            "usage": {"input_tokens": 10, "output_tokens": 1},
        },
    }


def _thinking_block(index, pieces, signature):
    events = [
        {
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "thinking", "thinking": "", "signature": ""},
        }
    ]
    for piece in pieces:
        events.append(
            {
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "thinking_delta", "thinking": piece},
            }
        )
    if signature:
        events.append(
            {
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "signature_delta", "signature": signature},
            }
        )
    events.append({"type": "content_block_stop", "index": index})
    return events


def _redacted_block(index, data):
    return [
        {
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "redacted_thinking", "data": data},
        },
        {"type": "content_block_stop", "index": index},
    ]


def _tool_use_block(index, tool_id, name, arguments):
    return [
        {
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "tool_use", "id": tool_id, "name": name, "input": {}},
        },
        {
            "type": "content_block_delta",
            "index": index,
            "delta": {"type": "input_json_delta", "partial_json": arguments},
        },
        {"type": "content_block_stop", "index": index},
    ]


def _message_end(stop_reason="tool_use"):
    return [
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason},
            "usage": {"output_tokens": 20},
        },
        {"type": "message_stop"},
    ]


def test_stream_keeps_anthropic_thinking_blocks():
    """Thinking text pieces are joined into one block with its signature; redacted blocks
    are kept as they arrive; tool calls are unaffected.

    Regression: streaming dropped thinking blocks, so with extended thinking on, LiteLLM
    (modify_params) removed the thinking setting after the first tool call.
    """
    events = (
        [_message_start()]
        + _thinking_block(0, ["Need the ", "weather."], "SIG_abc==")
        + _redacted_block(1, "REDACTED_xyz")
        + _tool_use_block(2, "toolu_1", "get_weather", '{"location": "Paris"}')
        + _message_end()
    )
    message = _stream_message(_anthropic_chunks(events))

    assert message.thinking_blocks == [
        {"type": "thinking", "thinking": "Need the weather.", "signature": "SIG_abc=="},
        {"type": "redacted_thinking", "data": "REDACTED_xyz"},
    ]
    assert [(c.id, c.function.name, c.function.arguments) for c in message.tool_calls] == [
        ("toolu_1", "get_weather", '{"location": "Paris"}')
    ]


def test_stream_keeps_signature_only_thinking_block():
    """Models that return only a signature (empty thinking text) still get their block,
    which the API requires to be passed back."""
    events = (
        [_message_start()]
        + _thinking_block(0, [], "SIG_only==")
        + _tool_use_block(1, "toolu_1", "read_file", '{"path": "a.md"}')
        + _message_end()
    )
    message = _stream_message(_anthropic_chunks(events))
    assert message.thinking_blocks == [
        {"type": "thinking", "thinking": "", "signature": "SIG_only=="}
    ]


def test_stream_keeps_multiple_thinking_blocks_separate():
    """Interleaved thinking: each block keeps its own text and signature."""
    events = (
        [_message_start()]
        + _thinking_block(0, ["first ", "thought"], "SIG_1")
        + _thinking_block(1, ["second thought"], "SIG_2")
        + _tool_use_block(2, "toolu_1", "read_file", '{"path": "a.md"}')
        + _message_end()
    )
    message = _stream_message(_anthropic_chunks(events))
    assert message.thinking_blocks == [
        {"type": "thinking", "thinking": "first thought", "signature": "SIG_1"},
        {"type": "thinking", "thinking": "second thought", "signature": "SIG_2"},
    ]


def test_stream_drops_unsigned_thinking_text():
    """Thinking text with no signature (e.g., a cut-off stream) isn't passed back as a
    block, since the API rejects unsigned blocks."""
    events = [_message_start()] + _thinking_block(0, ["cut off"], None)
    message = _stream_message(_anthropic_chunks(events))
    assert not getattr(message, "thinking_blocks", None)


def test_stream_without_thinking_has_no_thinking_blocks():
    """Ordinary responses don't get a thinking_blocks field."""
    message = _stream_message([_reasoning_chunk(content="hello")])
    assert not getattr(message, "thinking_blocks", None)


def test_streamed_thinking_blocks_keep_thinking_enabled_on_next_request(monkeypatch):
    """Round trip: with the streamed blocks in the history, LiteLLM keeps the thinking
    setting and sends the blocks back unchanged before the tool_use block."""
    import litellm
    from litellm.llms.anthropic.chat.transformation import AnthropicConfig

    monkeypatch.setattr(litellm, "modify_params", True)

    events = (
        [_message_start()]
        + _thinking_block(0, ["Need the ", "weather."], "SIG_abc==")
        + _redacted_block(1, "REDACTED_xyz")
        + _tool_use_block(2, "toolu_1", "get_weather", '{"location": "Paris"}')
        + _message_end()
    )
    message = _stream_message(_anthropic_chunks(events))

    tool_call = message.tool_calls[0]
    history = [
        {"role": "user", "content": "Weather in Paris?"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": tool_call.id,
                    "type": "function",
                    "function": {
                        "name": tool_call.function.name,
                        "arguments": tool_call.function.arguments,
                    },
                }
            ],
            "thinking_blocks": message.thinking_blocks,
        },
        {"role": "tool", "tool_call_id": tool_call.id, "content": "88F"},
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get the weather",
                "parameters": {"type": "object", "properties": {"location": {"type": "string"}}},
            },
        }
    ]
    request = AnthropicConfig().transform_request(
        model="claude-sonnet-4-5",
        messages=history,
        optional_params={
            "thinking": {"type": "enabled", "budget_tokens": 2000},
            "tools": tools,
            "max_tokens": 4000,
        },
        litellm_params={},
        headers={},
    )

    assert "thinking" in request, "LiteLLM dropped the thinking setting"
    assistant = [m for m in request["messages"] if m["role"] == "assistant"][0]
    assert [block["type"] for block in assistant["content"]] == [
        "thinking",
        "redacted_thinking",
        "tool_use",
    ]
    assert assistant["content"][0] == {
        "type": "thinking",
        "thinking": "Need the weather.",
        "signature": "SIG_abc==",
    }
    assert assistant["content"][1] == {"type": "redacted_thinking", "data": "REDACTED_xyz"}


def test_streamed_thinking_blocks_are_saved_by_agent(monkeypatch):
    """End to end: thinking blocks streamed by an Anthropic model are saved with the
    assistant message in the agent's history, so they're sent back with the tool result."""
    import litellm

    from patchpal.agent.function_calling import PatchPalAgent

    monkeypatch.setenv("PATCHPAL_STREAM_OUTPUT", "true")

    calls = []

    def fake_completion(**kwargs):
        assert kwargs.get("stream"), "expected a streaming call"
        calls.append(kwargs)
        if len(calls) == 1:
            events = (
                [_message_start()]
                + _thinking_block(0, ["Check ", "the file."], "SIG_agent==")
                + _tool_use_block(1, "toolu_1", "read_file", '{"path": "missing_file.md"}')
                + _message_end()
            )
        else:
            events = (
                [_message_start()]
                + [
                    {
                        "type": "content_block_start",
                        "index": 0,
                        "content_block": {"type": "text", "text": ""},
                    },
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": "Done."},
                    },
                    {"type": "content_block_stop", "index": 0},
                ]
                + _message_end("end_turn")
            )
        return iter(_anthropic_chunks(events))

    monkeypatch.setattr(litellm, "completion", fake_completion)

    agent = PatchPalAgent(model_id="anthropic/claude-sonnet-4-5")
    agent.run("read missing_file.md")

    tool_call_messages = [
        m for m in agent.messages if m.get("role") == "assistant" and m.get("tool_calls")
    ]
    assert tool_call_messages, "no assistant tool-call message recorded"
    assert tool_call_messages[0].get("thinking_blocks") == [
        {"type": "thinking", "thinking": "Check the file.", "signature": "SIG_agent=="}
    ]
    # The second request carried the blocks back with the tool result
    assert len(calls) >= 2
    sent = [m for m in calls[1]["messages"] if m.get("role") == "assistant" and m.get("tool_calls")]
    assert sent and sent[0].get("thinking_blocks"), "thinking blocks not sent back"
