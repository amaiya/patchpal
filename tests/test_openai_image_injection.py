"""Regression test: images read via tools must reach OpenAI-compatible models.

OpenAI-style APIs don't accept images inside tool results, so PatchPal holds
them as pending and injects them as a user message before the next LLM call.
Previously the pending images were cleared at the start of the next iteration
instead of injected, so the model never saw them.
"""

import base64
import json
from unittest.mock import Mock, patch

import pytest

# 1x1 transparent PNG
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@pytest.fixture(autouse=True)
def mock_memory_file(tmp_path, monkeypatch):
    """Prevent loading the user's actual MEMORY.md in tests."""
    fake_memory = tmp_path / "nonexistent" / "MEMORY.md"
    monkeypatch.setattr("patchpal.tools.common.MEMORY_FILE", fake_memory)
    return fake_memory


def _response(content, tool_calls=None):
    resp = Mock()
    resp.choices = [Mock()]
    msg = resp.choices[0].message
    msg.content = content
    msg.tool_calls = tool_calls
    msg.reasoning_content = None
    msg.reasoning = None
    msg.reasoning_text = None
    msg.thinking_blocks = None
    usage = Mock()
    usage.prompt_tokens = 10
    usage.completion_tokens = 5
    usage.cache_creation_input_tokens = None
    usage.cache_read_input_tokens = None
    usage.prompt_tokens_details = None
    resp.usage = usage
    return resp


def test_openai_image_from_tool_is_injected_before_next_call(tmp_path, monkeypatch):
    monkeypatch.setenv("PATCHPAL_STREAM_OUTPUT", "false")
    monkeypatch.setenv("PATCHPAL_ENABLE_MCP", "false")
    monkeypatch.setenv("PATCHPAL_BLOCK_IMAGES", "false")
    monkeypatch.chdir(tmp_path)

    image_path = tmp_path / "pic.png"
    image_path.write_bytes(PNG_BYTES)

    tool_call = Mock()
    tool_call.id = "call_img"
    tool_call.function.name = "read_file"
    # json.dumps escapes Windows backslashes (C:\Users\...), unlike an f-string
    tool_call.function.arguments = json.dumps({"path": str(image_path)})

    responses = [
        _response("Reading the image.", [tool_call]),
        _response("It is a tiny transparent image."),
    ]
    captured = []

    def fake_completion(**kwargs):
        captured.append(kwargs["messages"])
        return responses[len(captured) - 1]

    from patchpal.agent.function_calling import PatchPalAgent

    with patch("litellm.completion", side_effect=fake_completion):
        agent = PatchPalAgent(model_id="openai/inkling-2-mini")
        agent.run(f"What is in {image_path}?")

    assert len(captured) == 2
    second_call = captured[1]

    tool_idx = next(i for i, m in enumerate(second_call) if m.get("role") == "tool")
    image_msgs = [
        (i, m)
        for i, m in enumerate(second_call)
        if m.get("role") == "user"
        and isinstance(m.get("content"), list)
        and any(part.get("type") == "image_url" for part in m["content"])
    ]

    # The image must be sent to the model, as a user message after the tool result
    assert image_msgs, "image was not injected into the next LLM call"
    img_idx, img_msg = image_msgs[0]
    assert img_idx > tool_idx
    url = next(p for p in img_msg["content"] if p.get("type") == "image_url")["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")

    # The assistant tool-call message must be immediately followed by its tool result
    assistant_idx = next(
        i for i, m in enumerate(second_call) if m.get("role") == "assistant" and m.get("tool_calls")
    )
    assert second_call[assistant_idx + 1].get("role") == "tool"

    assert not agent.image_handler.has_pending_images()
