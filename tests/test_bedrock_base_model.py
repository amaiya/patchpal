"""Tests for passing the detected model of a Bedrock application inference profile to LiteLLM.

An application inference profile ARN doesn't name its model, so LiteLLM can't tell
whether the model supports adaptive thinking. It then sends a fixed thinking budget,
which Claude Opus 5.5 rejects. PatchPal finds the model through the AWS API and now
passes it to LiteLLM as base_model.
"""

import importlib
import json
from unittest.mock import MagicMock, patch

import litellm
import pytest

ARN = "arn:aws-us-gov:bedrock:us-gov-east-1:123456789012:application-inference-profile/abc123"
MODEL_ID = f"bedrock/converse/{ARN}"
DETECTED = "anthropic.claude-opus-5-5-v1:0"


def _bpu():
    # Import at call time: other tests delete patchpal modules from sys.modules
    return importlib.import_module("patchpal.agent.bedrock_profile_utils")


def test_capability_check_sends_base_model():
    """The startup check must carry base_model, or Opus 5.5 rejects it and caching is marked off."""
    calls = []

    def fake_completion(**kwargs):
        calls.append(kwargs)
        return MagicMock(_hidden_params={})

    bpu = _bpu()
    with (
        patch.object(bpu, "_extract_model_from_arn", return_value=DETECTED),
        patch.object(bpu.litellm, "completion", side_effect=fake_completion),
    ):
        caching, _ = bpu.detect_model_capabilities(MODEL_ID, {"reasoning_effort": "high"})

    assert caching is True
    assert calls[0]["base_model"] == DETECTED


@pytest.mark.parametrize(
    "user_kwargs, expected",
    [
        ({"reasoning_effort": "high"}, DETECTED),
        ({"base_model": "anthropic.claude-sonnet-4-5"}, "anthropic.claude-sonnet-4-5"),
    ],
    ids=["detected", "user-setting-kept"],
)
def test_agent_sends_base_model_on_every_call(monkeypatch, user_kwargs, expected):
    monkeypatch.setenv("PATCHPAL_ENABLE_MCP", "false")
    monkeypatch.setenv("PATCHPAL_AUDIT_LOG", "false")
    monkeypatch.setenv("PATCHPAL_STREAM_OUTPUT", "false")
    from patchpal.agent import create_agent

    with patch(
        "patchpal.agent.bedrock_profile_utils.detect_model_capabilities",
        return_value=(True, DETECTED),
    ):
        agent = create_agent(model_id=ARN, litellm_kwargs=user_kwargs)

    sent = []

    def fake_completion(**kwargs):
        sent.append(kwargs)
        message = litellm.Message(content="done", role="assistant")
        return litellm.ModelResponse(
            choices=[litellm.Choices(message=message, finish_reason="stop", index=0)],
            usage=litellm.Usage(prompt_tokens=10, completion_tokens=2, total_tokens=12),
        )

    with patch("litellm.completion", side_effect=fake_completion):
        agent.run("hi")

    assert sent and all(call.get("base_model") == expected for call in sent)


def test_litellm_sends_adaptive_thinking_to_arn_with_base_model():
    """LiteLLM's real Bedrock request builder: base_model gives adaptive thinking, still sent to the ARN."""
    from litellm.llms.custom_httpx.http_handler import HTTPHandler

    captured = {}

    def fake_post(self, url, *args, **kw):
        captured["url"] = str(url)
        captured["body"] = kw.get("data") or kw.get("json")
        raise RuntimeError("stop before sending")

    with patch.object(HTTPHandler, "post", fake_post), pytest.raises(Exception):
        litellm.completion(
            model=MODEL_ID,
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=32000,
            aws_access_key_id="test",
            aws_secret_access_key="test",
            aws_region_name="us-gov-east-1",
            reasoning_effort="high",
            base_model=DETECTED,
        )

    body = captured["body"]
    body = json.loads(body) if isinstance(body, (str, bytes)) else body
    assert "application-inference-profile" in captured["url"]
    assert body["additionalModelRequestFields"]["thinking"]["type"] == "adaptive"
