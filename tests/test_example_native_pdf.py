"""Tests for the example custom tool examples/tools/native_pdf.py (read_pdf_native)."""

import copy
import io
import json
import os
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

os.environ["PATCHPAL_ENABLE_MCP"] = "false"
os.environ["PATCHPAL_STREAM_OUTPUT"] = "false"

TOOL_FILE = Path(__file__).parent.parent / "examples" / "tools" / "native_pdf.py"


@pytest.fixture
def read_pdf_native(tmp_path):
    """Load the tool the way PatchPal does, from a tools directory."""
    from patchpal.tools.tool_schema import discover_tools

    tools_dir = tmp_path / "tools"
    tools_dir.mkdir()
    shutil.copy(TOOL_FILE, tools_dir / "native_pdf.py")
    tools = {t.__name__: t for t in discover_tools(tools_dir=tools_dir)}
    assert set(tools) == {"read_pdf_native"}
    return tools["read_pdf_native"]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")
    monkeypatch.setenv("PATCHPAL_BLOCK_IMAGES", "false")
    monkeypatch.delenv("PATCHPAL_CONTEXT_LIMIT", raising=False)
    monkeypatch.setattr("patchpal.tools.common.MEMORY_FILE", tmp_path / "none" / "MEMORY.md")
    monkeypatch.setattr("patchpal.tools.mcp.load_mcp_tools", lambda config_path=None: ([], {}))
    monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", tmp_path.resolve())
    monkeypatch.chdir(tmp_path)
    colors = ["red", "green", "blue"]
    pages = [Image.new("RGB", (300, 200), c) for c in colors]
    pages[0].save(tmp_path / "doc.pdf", format="PDF", save_all=True, append_images=pages[1:])
    return tmp_path


def _response(content, tool_calls=None):
    from types import SimpleNamespace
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


def _call(call_id, **args):
    from litellm.types.utils import ChatCompletionMessageToolCall, Function

    return ChatCompletionMessageToolCall(
        id=call_id,
        type="function",
        function=Function(
            name="read_pdf_native", arguments=json.dumps({"path": "doc.pdf", **args})
        ),
    )


def _run(tool, model_id, calls, followups=0):
    """Run an agent whose LLM makes the given tool calls; return (agent, requests)."""
    from patchpal.agent.function_calling import PatchPalAgent

    responses = [_response("", [c]) for c in calls] + [_response("Done.")]
    responses += [_response(f"answer {i}") for i in range(followups)]
    requests = []

    def fake(**kwargs):
        requests.append(copy.deepcopy(kwargs))
        return responses[len(requests) - 1]

    with (
        patch("litellm.completion", side_effect=fake),
        patch("litellm.completion_cost", return_value=0.0),
    ):
        agent = PatchPalAgent(model_id=model_id, custom_tools=[tool])
        agent.run("Read doc.pdf")
        for i in range(followups):
            agent.run(f"question {i}")
    return agent, requests


def _tool_results(messages, call_id):
    return [m for m in messages if m.get("tool_call_id") == call_id]


def _text(msg) -> str:
    """Text of a message (cache markers turn string content into a text-block list)."""
    content = msg["content"]
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if b.get("type") == "text")
    return str(content)


def _pdf_blocks(msg):
    content = msg["content"]
    if not isinstance(content, list):
        return []
    return [
        b
        for b in content
        if b.get("type") == "image_url" and b["image_url"]["url"].startswith("data:application/pdf")
    ]


def _pdf_pages(block) -> int:
    import base64

    import pypdf

    data = base64.b64decode(block["image_url"]["url"].split(",", 1)[1])
    return len(pypdf.PdfReader(io.BytesIO(data)).pages)


def test_schema(read_pdf_native):
    from patchpal.tools.tool_schema import function_to_tool_schema

    schema = function_to_tool_schema(read_pdf_native)["function"]
    assert schema["name"] == "read_pdf_native"
    assert schema["parameters"]["required"] == ["path"]
    assert set(schema["parameters"]["properties"]) == {"path", "pages"}


def _attached_pdfs(messages):
    """PDF attachments anywhere in the request (tool results or injected user messages)."""
    import base64

    import pypdf

    found = []
    for m in messages:
        content = m.get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if b.get("type") == "image_url":
                url = b["image_url"]["url"]
            elif b.get("type") == "file":
                url = b["file"]["file_data"]
            else:
                continue
            if url.startswith("data:application/pdf;base64,"):
                data = base64.b64decode(url.split(",", 1)[1])
                found.append((m["role"], b["type"], len(pypdf.PdfReader(io.BytesIO(data)).pages)))
    return found


def test_sends_native_document_claude(repo, read_pdf_native):
    from litellm.litellm_core_utils.prompt_templates.factory import anthropic_messages_pt

    _, requests = _run(read_pdf_native, "anthropic/claude-sonnet-4-5", [_call("p1")])
    assert _attached_pdfs(requests[1]["messages"]) == [("tool", "image_url", 3)]
    conv = [m for m in requests[1]["messages"] if m["role"] != "system"]
    tool_result = anthropic_messages_pt(conv, model="claude-sonnet-4-5", llm_provider="anthropic")[
        -1
    ]["content"][0]
    assert [c["type"] for c in tool_result["content"]] == ["text", "document"]
    assert tool_result["content"][1]["source"]["media_type"] == "application/pdf"


@pytest.mark.parametrize(
    "model_id",
    ["bedrock/us.anthropic.claude-sonnet-4-5-20250929-v1:0", "bedrock/us.amazon.nova-pro-v1:0"],
)
def test_sends_native_document_bedrock(repo, read_pdf_native, model_id):
    from litellm.litellm_core_utils.prompt_templates.factory import _bedrock_converse_messages_pt

    _, requests = _run(read_pdf_native, model_id, [_call("p1")])
    assert _attached_pdfs(requests[1]["messages"]) == [("tool", "image_url", 3)]
    conv = [m for m in requests[1]["messages"] if m["role"] != "system"]
    out = _bedrock_converse_messages_pt(
        conv, model=model_id.split("/", 1)[1], llm_provider="bedrock_converse"
    )
    tool_result = next(c for m in out for c in m["content"] if "toolResult" in c)
    assert any(
        c.get("document", {}).get("format") == "pdf" for c in tool_result["toolResult"]["content"]
    )


def test_sends_native_document_gemini(repo, read_pdf_native):
    from litellm.llms.vertex_ai.gemini.transformation import _gemini_convert_messages_with_history

    _, requests = _run(read_pdf_native, "gemini/gemini-2.5-pro", [_call("p1")])
    assert _attached_pdfs(requests[1]["messages"]) == [("tool", "image_url", 3)]
    conv = [m for m in requests[1]["messages"] if m["role"] != "system"]
    parts = [
        p
        for c in _gemini_convert_messages_with_history(messages=conv, model="gemini-2.5-pro")
        for p in c["parts"]
    ]
    assert any(p.get("inline_data", {}).get("mime_type") == "application/pdf" for p in parts)


def test_sends_native_document_openai(repo, read_pdf_native):
    """OpenAI gets the PDF as a file block in a user message, not as image_url."""
    from litellm.llms.openai.chat.gpt_transformation import OpenAIGPTConfig

    _, requests = _run(read_pdf_native, "openai/gpt-4o", [_call("p1")])
    messages = requests[1]["messages"]
    assert _attached_pdfs(messages) == [("user", "file", 3)]
    file_block = next(
        b
        for m in messages
        if isinstance(m.get("content"), list)
        for b in m["content"]
        if b.get("type") == "file"
    )
    assert file_block["file"]["filename"] == "doc.pdf"
    tool_result = _tool_results(messages, "p1")[0]
    assert "attached as a native PDF document" in _text(tool_result)
    # LiteLLM keeps it as OpenAI's file input
    out = OpenAIGPTConfig().transform_request(
        model="gpt-4o",
        messages=[{"role": "user", "content": [file_block]}],
        optional_params={},
        litellm_params={},
        headers={},
    )
    assert out["messages"][0]["content"][0]["type"] == "file"


def test_page_selection(repo, read_pdf_native):
    _, requests = _run(read_pdf_native, "anthropic/claude-sonnet-4-5", [_call("p1", pages="2-3")])
    assert _attached_pdfs(requests[1]["messages"]) == [("tool", "image_url", 2)]


@pytest.mark.parametrize(
    "model_id",
    ["ollama_chat/qwen3", "bedrock/meta.llama3", "mistral/mistral-large-latest", "xai/grok-4"],
)
def test_other_models_refused(repo, read_pdf_native, model_id):
    _, requests = _run(read_pdf_native, model_id, [_call("p1")])
    result = _tool_results(requests[1]["messages"], "p1")[0]
    assert not _pdf_blocks(result)
    assert "doesn't support PDF input" in _text(result)
    assert "read_file" in _text(result)
    assert "application/pdf;base64" not in json.dumps(requests[1]["messages"], default=str)


def test_not_a_pdf_refused(repo, read_pdf_native):
    (repo / "notes.pdf").write_text("not really a pdf")
    _, requests = _run(
        read_pdf_native, "anthropic/claude-sonnet-4-5", [_call("p1", path="notes.pdf")]
    )
    assert "is not a PDF file" in _text(_tool_results(requests[1]["messages"], "p1")[0])


@pytest.mark.parametrize("model_id", ["anthropic/claude-sonnet-4-5", "openai/gpt-4o"])
def test_budget_limits_and_counts_earlier_pdfs(repo, read_pdf_native, monkeypatch, model_id):
    # 40K context: 20% / 4,000 tokens per page = room for 2 pages of native PDFs
    monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "40000")
    agent, requests = _run(
        read_pdf_native,
        model_id,
        [_call("p1"), _call("p2", pages="1-2"), _call("p3", pages="3")],
    )
    final = requests[-1]["messages"]
    first = _text(_tool_results(final, "p1")[0])
    assert "would put more than 20% of the context window" in first
    assert "pages='1-2'" in first  # Suggests a range that fits
    # Only the 2-page PDF was attached (in the tool result, or a user message for OpenAI)
    assert [pages for _, _, pages in _attached_pdfs(final)] == [2]
    # The 2 pages already attached use up the budget
    third = _text(_tool_results(final, "p3")[0])
    assert "room for 0 more pages" in third


def test_pruning_frees_budget_and_compaction_is_clean(repo, read_pdf_native, monkeypatch):
    from patchpal.tools.document_images import MULTIMODAL_PREFIX  # noqa: F401

    agent, _ = _run(read_pdf_native, "anthropic/claude-sonnet-4-5", [_call("p1")], followups=4)

    # Pruning drops the attachment (and so frees the budget) without leaking base64
    pruned, saved = agent.context_manager.prune_tool_outputs(agent.messages, force=True)
    result = _tool_results(pruned, "p1")[0]
    assert isinstance(result["content"], str)
    assert "1 image(s) removed by pruning" in result["content"]
    assert "base64" not in result["content"]
    assert saved > 0
    pages_in_conversation = read_pdf_native.__wrapped__.__globals__["_pages_in_conversation"]
    assert pages_in_conversation(agent) == 3
    agent.messages = pruned
    assert pages_in_conversation(agent) == 0  # Budget freed

    # Compaction sends no PDF data and leaves a valid history
    from tests.test_document_images_context import _assert_tool_pairs, _summary_response, _text_of

    with (
        patch("litellm.completion", return_value=_summary_response()) as completion,
        patch("litellm.completion_cost", return_value=0.0),
    ):
        agent._perform_auto_compaction()
    sent = completion.call_args.kwargs["messages"]
    assert "application/pdf;base64" not in _text_of(sent)
    assert not any(_pdf_blocks(m) for m in sent if m.get("role") == "tool")
    _assert_tool_pairs(agent.messages)


def test_prompt_cache_prefix_stable(repo, read_pdf_native):
    from tests.test_document_images_context import _count_markers, _strip_cache_markers

    agent, requests = _run(
        read_pdf_native, "anthropic/claude-sonnet-4-5", [_call("p1")], followups=1
    )
    for prev, cur in zip(requests, requests[1:]):
        before = _strip_cache_markers(prev["messages"])
        assert _strip_cache_markers(cur["messages"])[: len(before)] == before
        assert _count_markers(cur["messages"]) <= 4
    assert _count_markers(agent.messages) == 0


def test_sensitive_files_blocked(repo, read_pdf_native):
    (repo / ".env").write_text("SECRET=1")
    with pytest.raises(ValueError):
        read_pdf_native(".env")


def test_file_size_limit(repo, read_pdf_native, monkeypatch):
    # Lower the 20 MB limit to 1 KB so the small test PDF is over it
    monkeypatch.setitem(read_pdf_native.__wrapped__.__globals__, "MAX_PDF_BYTES", 1024)
    _, requests = _run(read_pdf_native, "anthropic/claude-sonnet-4-5", [_call("p1")])
    result = _tool_results(requests[1]["messages"], "p1")[0]
    assert not _pdf_blocks(result)
    assert "is larger than" in _text(result)


def test_openai_compaction_frees_budget(repo, read_pdf_native):
    """OpenAI's PDF is in a user message, which pruning doesn't touch; compaction frees it."""
    from tests.test_document_images_context import (
        _assert_tool_pairs,
        _summary_response,
        _text_of,
    )

    agent, _ = _run(read_pdf_native, "openai/gpt-4o", [_call("p1")], followups=6)
    pages_in_conversation = read_pdf_native.__wrapped__.__globals__["_pages_in_conversation"]
    assert pages_in_conversation(agent) == 3

    with (
        patch("litellm.completion", return_value=_summary_response()) as completion,
        patch("litellm.completion_cost", return_value=0.0),
    ):
        agent._perform_auto_compaction()
    assert "application/pdf;base64" not in _text_of(completion.call_args.kwargs["messages"])
    assert pages_in_conversation(agent) == 0  # The old attachment was summarized away
    _assert_tool_pairs(agent.messages)
