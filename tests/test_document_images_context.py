"""Document results with images (read_file include_images) through pruning and compaction.

These messages hold several images plus a lot of text. They must never leak base64 into
text (pruning summaries, compaction requests, TinyAgent handoff files), must still be
shrinkable when the context is full, and must keep tool calls paired with their results.
"""

import base64
import os

os.environ["PATCHPAL_ENABLE_MCP"] = "false"
os.environ["PATCHPAL_STREAM_OUTPUT"] = "false"

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from litellm.types.utils import ChatCompletionMessageToolCall, Function

# Page-sized image data (~200 KB of base64 each)
B64 = base64.b64encode(os.urandom(150_000)).decode("ascii")
IMAGES = [{"mime": "image/jpeg", "data": B64, "label": f"page {i}"} for i in range(1, 6)]
DOC_TEXT = "\n".join(f"line {i} of the document" for i in range(3000))


def _leaks(text: str) -> bool:
    """True if base64 image data or a Python repr of content blocks ended up in text."""
    return B64[:64] in text or B64[-64:] in text or "'type':" in text or "base64," in text


def _call(call_id, name="read_file"):
    return ChatCompletionMessageToolCall(
        id=call_id, type="function", function=Function(name=name, arguments='{"path": "r.pdf"}')
    )


def _doc_turn(call_id, model_id="anthropic/claude-sonnet-4-5"):
    """A user turn where the agent reads a document with images."""
    from patchpal.tools.image_handler import ImageHandler

    msgs = [
        {"role": "user", "content": f"read the report ({call_id})"},
        {"role": "assistant", "content": "", "tool_calls": [_call(call_id)]},
    ]
    ImageHandler(model_id).add_multimodal_tool_result(msgs, call_id, "read_file", DOC_TEXT, IMAGES)
    msgs.append({"role": "assistant", "content": "It shows a chart."})
    return msgs


def _history():
    """An old document read followed by several ordinary turns."""
    msgs = _doc_turn("doc1")
    for i in range(3):
        msgs += [
            {"role": "user", "content": f"question {i}"},
            {"role": "assistant", "content": "", "tool_calls": [_call(f"c{i}", "add")]},
            {"role": "tool", "tool_call_id": f"c{i}", "name": "add", "content": "2"},
            {"role": "assistant", "content": f"answer {i}"},
        ]
    return msgs


def _assert_tool_pairs(messages):
    """Every tool result follows an assistant message that made that call, and vice versa."""
    pending = set()
    for msg in messages:
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            assert not pending, f"tool calls without results: {pending}"
            pending = {getattr(tc, "id", None) or tc.get("id") for tc in msg["tool_calls"]}
        elif msg.get("role") == "tool":
            assert msg["tool_call_id"] in pending, f"orphaned result {msg['tool_call_id']}"
            pending.discard(msg["tool_call_id"])
    assert not pending, f"tool calls without results: {pending}"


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


# --- Pruning ---


@pytest.mark.parametrize("intelligent", [False, True])
def test_prune_tool_outputs_drops_images_without_leaking(intelligent):
    from patchpal.context import ContextManager

    cm = ContextManager("anthropic/claude-sonnet-4-5", "system prompt")
    messages = _history()
    doc_tokens = cm.estimator.estimate_message_tokens(messages[2])

    pruned, saved = cm.prune_tool_outputs(messages, intelligent=intelligent, force=True)

    doc = pruned[2]
    assert isinstance(doc["content"], str)
    assert not _leaks(doc["content"])
    assert "5 image(s) removed by pruning" in doc["content"]
    if intelligent:
        assert "line 0 of the document" in doc["content"]  # Summary of the real text
    # Savings are measured with the real estimate, not the size of the base64 data
    assert 0 < saved <= doc_tokens
    _assert_tool_pairs(pruned)


def test_emergency_pruning_truncates_document_text_keeps_images(agent):
    agent.messages = _history()
    saved = agent._prune_tool_outputs_inline(max_chars=1_000, truncation_message=" [cut]")

    content = agent.messages[2]["content"]
    assert saved > 0
    assert content[0]["text"].endswith(" [cut]")
    assert len(content[0]["text"]) < 1_100
    assert sum(1 for b in content if b.get("type") == "image_url") == 5


# --- Compaction ---


def test_compaction_with_document_images(agent):
    agent.messages = _history()

    with (
        patch("litellm.completion", return_value=_summary_response()) as completion,
        patch("litellm.completion_cost", return_value=0.0),
    ):
        agent._perform_auto_compaction()

    # The summary request has the document text but no image data
    sent = completion.call_args.kwargs["messages"]
    joined = "\n".join(str(m["content"]) for m in sent)
    assert "line 0 of the document" in joined
    assert "[non-text content omitted]" in joined
    assert B64[:64] not in joined
    # The old document read was compacted away, and the history is still valid
    assert not any(
        isinstance(m.get("content"), list)
        and any(b.get("type") == "image_url" for b in m["content"])
        for m in agent.messages
    )
    _assert_tool_pairs(agent.messages)


def test_compaction_keeps_recent_document_read_intact(agent):
    """A document read in the last turns is kept, still paired and still multimodal."""
    agent.messages = _history() + _doc_turn("doc2")

    with (
        patch("litellm.completion", return_value=_summary_response()),
        patch("litellm.completion_cost", return_value=0.0),
    ):
        agent._perform_auto_compaction()

    recent = [m for m in agent.messages if m.get("tool_call_id") == "doc2"]
    assert len(recent) == 1
    assert sum(1 for b in recent[0]["content"] if b.get("type") == "image_url") == 5
    _assert_tool_pairs(agent.messages)


def test_tiny_handoff_with_document_images(tmp_path, monkeypatch):
    from patchpal.agent import PatchPalAgent, create_tiny_agent

    monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "8192")
    monkeypatch.setattr("patchpal.tools.common.PATCHPAL_DIR", tmp_path)
    monkeypatch.setattr("patchpal.tools.common.MEMORY_FILE", tmp_path / "none" / "MEMORY.md")
    monkeypatch.setattr(PatchPalAgent, "_load_project_memory", lambda self: None)
    monkeypatch.setattr("patchpal.tools.mcp.load_mcp_tools", lambda config_path=None: ([], {}))
    agent = create_tiny_agent(model_id="anthropic/claude-sonnet-4-5")
    agent.messages = _history()

    with (
        patch("litellm.completion", return_value=_summary_response()) as completion,
        patch("litellm.completion_cost", return_value=0.0),
    ):
        agent._perform_handoff_compaction()

    sent = completion.call_args.kwargs["messages"]
    assert B64[:64] not in "\n".join(str(m["content"]) for m in sent)

    # The saved history (which the agent may grep later) has the text, not the image data
    history_files = list((tmp_path / "history").glob("handoff_*.md"))
    assert len(history_files) == 1
    saved = history_files[0].read_text(encoding="utf-8")
    assert "line 0 of the document" in saved
    assert not _leaks(saved)
    _assert_tool_pairs(agent.messages)


def _text_of(messages) -> str:
    """All text the model would read as text (strings and text blocks, not image blocks)."""
    parts = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            parts += [str(b.get("text", "")) for b in content if b.get("type") == "text"]
        else:
            parts.append(str(content or ""))
    return "\n".join(parts)


def test_openai_document_read_survives_compaction(agent):
    """OpenAI-style: images live in an injected user message; compaction stays valid."""
    from patchpal.tools.image_handler import ImageHandler

    agent.model_id = "openai/gpt-4o"
    handler = ImageHandler("openai/gpt-4o")
    # Same order the agent produces: call, text tool result, injected images, answer
    msgs = [
        {"role": "user", "content": "read the report"},
        {"role": "assistant", "content": "", "tool_calls": [_call("doc1")]},
    ]
    handler.add_multimodal_tool_result(msgs, "doc1", "read_file", DOC_TEXT, IMAGES)
    handler.inject_pending_images(msgs)
    msgs.append({"role": "assistant", "content": "It shows a chart."})
    assert isinstance(msgs[2]["content"], str)  # Tool result is text-only for OpenAI
    agent.messages = msgs + _history()[4:]

    with (
        patch("litellm.completion", return_value=_summary_response()) as completion,
        patch("litellm.completion_cost", return_value=0.0),
    ):
        agent._perform_auto_compaction()

    sent = completion.call_args.kwargs["messages"]
    assert not _leaks(_text_of(sent))
    assert not _leaks(_text_of(agent.messages))
    _assert_tool_pairs(agent.messages)


# --- Prompt caching ---


def _strip_cache_markers(messages):
    """Messages as the provider caches them, minus breakpoint markers.

    A marked string becomes a one-text-block list; providers treat both the same.
    """
    out = []
    for m in messages:
        m = {k: v for k, v in m.items() if k != "metadata"}
        content = m.get("content")
        if isinstance(content, list):
            content = [
                {k: v for k, v in b.items() if k not in ("cache_control", "cachePoint")}
                for b in content
            ]
            if len(content) == 1 and content[0].get("type") == "text":
                content = content[0]["text"]
            m["content"] = content
        if m.get("tool_calls"):
            m["tool_calls"] = [
                (tc.get("id"), tc["function"]["name"], tc["function"]["arguments"])
                if isinstance(tc, dict)
                else (tc.id, tc.function.name, tc.function.arguments)
                for tc in m["tool_calls"]
            ]
        out.append(m)
    return out


def _count_markers(messages):
    return sum(
        1
        for m in messages
        if isinstance(m.get("content"), list)
        for b in m["content"]
        if isinstance(b, dict) and ("cache_control" in b or "cachePoint" in b)
    )


def _cache_positions(messages):
    """Flatten messages into Anthropic cache-lookback positions; True where a marker is.

    Conservative: blocks nested inside a tool result count as separate positions (the
    docs only say a run of tool_result blocks counts as one).
    """
    positions = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            positions += [
                isinstance(b, dict) and ("cache_control" in b or "cachePoint" in b) for b in content
            ]
        elif content:
            positions.append(False)
        positions += [False] * len(m.get("tool_calls") or [])
    return positions


def _tool_call_response(call_id, args):
    from unittest.mock import Mock

    tc = Mock()
    tc.id = call_id
    tc.function.name = "read_file"
    tc.function.arguments = args
    return _text_response("", [tc])


def _text_response(content, tool_calls=None):
    from unittest.mock import Mock

    resp = Mock()
    resp.choices = [Mock()]
    msg = resp.choices[0].message
    msg.content = content
    msg.tool_calls = tool_calls
    msg.reasoning_content = None
    msg.reasoning = None
    msg.reasoning_text = None
    msg.thinking_blocks = None
    resp.usage = SimpleNamespace(
        prompt_tokens=10,
        completion_tokens=5,
        cache_creation_input_tokens=None,
        cache_read_input_tokens=None,
        prompt_tokens_details=None,
    )
    return resp


@pytest.mark.parametrize("backend", ["pypdf", "pdfium", "pymupdf"])
@pytest.mark.parametrize(
    "model_id",
    [
        "anthropic/claude-sonnet-4-5",
        "bedrock/us.anthropic.claude-sonnet-4-5-20250929-v1:0",
        "openai/gpt-4o",
    ],
)
def test_prompt_cache_prefix_stable_across_document_reads(tmp_path, monkeypatch, model_id, backend):
    """Each request must start with the previous request's content (cache prefix intact),
    with at most 4 cache markers, and markers must not leak into the agent's history."""
    import copy
    import json

    from PIL import Image

    import patchpal.tools.common

    if backend == "pymupdf" and not patchpal.tools.common.PYMUPDF_AVAILABLE:
        pytest.skip("PyMuPDF not installed")
    if backend == "pdfium" and not patchpal.tools.common.PYPDFIUM2_AVAILABLE:
        pytest.skip("pypdfium2 not installed")
    if backend != "pymupdf":
        monkeypatch.setattr(patchpal.tools.common, "PYMUPDF_AVAILABLE", False)
    if backend == "pypdf":
        monkeypatch.setattr(patchpal.tools.common, "PYPDFIUM2_AVAILABLE", False)
    monkeypatch.setenv("PATCHPAL_BLOCK_IMAGES", "false")
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")
    monkeypatch.setattr("patchpal.tools.common.MEMORY_FILE", tmp_path / "none" / "MEMORY.md")
    monkeypatch.setattr("patchpal.tools.mcp.load_mcp_tools", lambda config_path=None: ([], {}))
    monkeypatch.chdir(tmp_path)

    pdf = tmp_path / "scan.pdf"
    # 10 distinct pages = the default PATCHPAL_MAX_DOC_IMAGES, the largest result
    pages = [Image.new("RGB", (300, 200), (25 * i, 100, 255 - 25 * i)) for i in range(10)]
    pages[0].save(pdf, format="PDF", save_all=True, append_images=pages[1:])

    # Turn 1: read with images, then plain, then answer. Turn 2: another image read.
    responses = [
        _tool_call_response("r1", json.dumps({"path": str(pdf), "include_images": True})),
        _tool_call_response("r2", json.dumps({"path": str(pdf)})),
        _text_response("Ten colored pages."),
        _tool_call_response(
            "r3", json.dumps({"path": str(pdf), "include_images": True, "pages": "2"})
        ),
        _text_response("Page 2 is blue."),
    ]
    requests = []

    def fake_completion(**kwargs):
        requests.append(copy.deepcopy(kwargs))
        return responses[len(requests) - 1]

    from patchpal.agent.function_calling import PatchPalAgent

    with (
        patch("litellm.completion", side_effect=fake_completion),
        patch("litellm.completion_cost", return_value=0.0),
    ):
        agent = PatchPalAgent(model_id=model_id)
        agent.run("Describe scan.pdf")
        agent.run("What color is page 2?")

    assert len(requests) == 5
    for prev, cur in zip(requests, requests[1:]):
        assert cur["tools"] == prev["tools"]
        before = _strip_cache_markers(prev["messages"])
        after = _strip_cache_markers(cur["messages"])
        assert after[: len(before)] == before, "cache prefix changed between requests"

    for req in requests:
        assert _count_markers(req["messages"]) <= 4
    if not model_id.startswith("openai/"):  # OpenAI caches prefixes automatically, no markers
        assert all(_count_markers(req["messages"]) > 0 for req in requests)
        # Anthropic looks back at most 20 positions from each breakpoint for an earlier
        # entry. The previous request's last write must be inside some breakpoint's window,
        # or the cached conversation is missed and written again
        for prev, cur in zip(requests, requests[1:]):
            prev_pos = _cache_positions(prev["messages"])
            cur_pos = _cache_positions(cur["messages"])
            last_write = max(i for i, marked in enumerate(prev_pos) if marked)
            breakpoints = [i for i, marked in enumerate(cur_pos) if marked]
            assert any(0 <= bp - last_write < 20 for bp in breakpoints), (
                f"previous cache entry at position {last_write} is outside the lookback "
                f"window of every breakpoint {breakpoints}"
            )

    # Images were really sent, and markers never persisted into the history
    assert any(
        isinstance(m.get("content"), list)
        and any(b.get("type") == "image_url" for b in m["content"])
        for m in requests[-1]["messages"]
    )
    assert _count_markers(agent.messages) == 0
