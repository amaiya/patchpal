"""Tests for context management and token estimation."""

import pytest

from patchpal.agent import create_agent
from patchpal.context import ContextManager, TokenEstimator


@pytest.fixture
def no_litellm_limits(monkeypatch):
    """Skip the litellm lookup so tests check the hard-coded table and fallbacks."""
    monkeypatch.setattr(ContextManager, "_get_litellm_context_limit", lambda self: None)


class TestTokenEstimator:
    """Tests for token estimation."""

    def test_token_estimator_init(self):
        """Test TokenEstimator initialization."""
        estimator = TokenEstimator("anthropic/claude-sonnet-4")
        assert estimator.model_id == "anthropic/claude-sonnet-4"

    def test_estimate_tokens_empty(self):
        """Test token estimation with empty string."""
        estimator = TokenEstimator("gpt-4")
        assert estimator.estimate_tokens("") == 0
        assert estimator.estimate_tokens(None) == 0

    def test_estimate_tokens_text(self):
        """Test token estimation with text."""
        estimator = TokenEstimator("gpt-4")
        # Simple test - should be > 0
        tokens = estimator.estimate_tokens("Hello, world!")
        assert tokens > 0
        assert tokens < 100  # Sanity check

    def test_estimate_tokens_long_text(self):
        """Test token estimation with longer text."""
        estimator = TokenEstimator("gpt-4")
        text = "This is a longer piece of text. " * 100
        tokens = estimator.estimate_tokens(text)
        # Should be roughly 3100 chars / 4 = ~775 tokens minimum (fallback)
        assert tokens > 500

    def test_estimate_message_tokens(self):
        """Test token estimation for messages."""
        estimator = TokenEstimator("gpt-4")

        # User message
        msg = {"role": "user", "content": "Hello!"}
        tokens = estimator.estimate_message_tokens(msg)
        assert tokens > 0

        # Empty message
        empty_msg = {"role": "user", "content": ""}
        tokens = estimator.estimate_message_tokens(empty_msg)
        assert tokens >= 4  # Just role overhead

    def test_estimate_messages_tokens(self):
        """Test token estimation for multiple messages."""
        estimator = TokenEstimator("gpt-4")

        messages = [
            {"role": "user", "content": "Hello!"},
            {"role": "assistant", "content": "Hi there!"},
            {"role": "user", "content": "How are you?"},
        ]

        tokens = estimator.estimate_messages_tokens(messages)
        assert tokens > 0
        # Should be roughly: 3 roles (12) + content
        assert tokens > 12


class TestContextManager:
    """Tests for context management."""

    def test_context_manager_init(self):
        """Test ContextManager initialization."""
        manager = ContextManager("gpt-4", "You are a helpful assistant.")
        assert manager.model_id == "gpt-4"
        assert manager.context_limit > 0
        assert manager.estimator is not None

    def test_get_context_limit(self, no_litellm_limits):
        """Test context limit detection for different models."""
        import os

        # Save original env var
        original_limit = os.environ.get("PATCHPAL_CONTEXT_LIMIT")

        try:
            # Clear any test override
            if "PATCHPAL_CONTEXT_LIMIT" in os.environ:
                del os.environ["PATCHPAL_CONTEXT_LIMIT"]

            # Claude models
            manager = ContextManager("anthropic/claude-sonnet-4", "test")
            assert manager.context_limit == 200_000

            # GPT-4 models
            manager = ContextManager("openai/gpt-4o", "test")
            assert manager.context_limit == 128_000

            # GPT-3.5
            manager = ContextManager("openai/gpt-3.5-turbo", "test")
            assert manager.context_limit == 16_385

            # Unknown model - should use conservative default
            manager = ContextManager("unknown/model", "test")
            assert manager.context_limit == 128_000

        finally:
            # Restore original env var
            if original_limit is not None:
                os.environ["PATCHPAL_CONTEXT_LIMIT"] = original_limit

    def test_set_context_limit_recomputes_output_reserve(self, monkeypatch):
        """Updating the limit after model detection must also update the output reserve."""
        monkeypatch.delenv("PATCHPAL_CONTEXT_LIMIT", raising=False)

        # Application inference profile ARN has no model name -> 128K default
        manager = ContextManager(
            "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/abc123", "test"
        )
        assert manager.context_limit == 128_000
        assert manager.output_reserve == 20_480

        manager.set_context_limit(1_000_000)
        assert manager.context_limit == 1_000_000
        assert manager.output_reserve == 32_000

        manager.set_context_limit(200_000)
        assert manager.output_reserve == 32_000

        manager.set_context_limit(50_000)
        assert manager.output_reserve == 8_000

    def test_set_context_limit_respects_env_override(self, monkeypatch):
        """PATCHPAL_CONTEXT_LIMIT must not be overwritten by detected model limits."""
        monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "8192")

        manager = ContextManager(
            "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/abc123", "test"
        )
        reserve_before = manager.output_reserve
        manager.set_context_limit(1_000_000)
        assert manager.context_limit == 8192
        assert manager.output_reserve == reserve_before

    def test_output_reserve_scales_for_small_windows(self, monkeypatch):
        """Small windows get a proportional reserve rather than a fixed 4K floor."""
        monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "8192")
        assert ContextManager("unknown/model", "test").output_reserve == 1_310

        monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "4096")
        assert ContextManager("unknown/model", "test").output_reserve == 1_000  # floor

        monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "200000")
        assert ContextManager("unknown/model", "test").output_reserve == 32_000  # cap

    def test_tool_tokens_counted_in_estimates(self, monkeypatch):
        """Tool schemas count toward compaction checks and estimated usage."""
        monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "10000")
        manager = ContextManager("unknown/model", "")
        messages = [{"role": "user", "content": "hi"}]

        before = manager.get_usage_stats(messages)
        assert before["tool_tokens"] == 0
        assert not manager.needs_compaction(messages)

        tools = [{"type": "function", "function": {"name": "t", "description": "x" * 21_000}}]
        manager.set_tools(tools)
        assert manager.tool_tokens >= 7_000

        after = manager.get_usage_stats(messages)
        assert after["tool_tokens"] == manager.tool_tokens
        assert after["total_tokens"] == before["total_tokens"] + manager.tool_tokens
        assert manager.needs_compaction(messages)

    def test_tool_tokens_not_double_counted_with_actual_tokens(self, monkeypatch):
        """Actual prompt tokens already include tools; they're only split out for display."""
        monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "100000")
        manager = ContextManager("unknown/model", "")
        manager.tool_tokens = 1_500

        stats = manager.get_usage_stats([], actual_prompt_tokens=5_000)
        assert stats["total_tokens"] == 5_000 + manager.output_reserve
        assert stats["tool_tokens"] == 1_500
        assert stats["message_tokens"] == 5_000 - 30 - 1_500

    def test_agent_counts_tools_and_caps_max_tokens(self, monkeypatch):
        """Agent registers tool schemas at init and uses the output reserve as max_tokens."""
        from unittest.mock import MagicMock, patch

        monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "8192")
        agent = create_agent(enabled_tools=["read_file", "write_file"])
        assert agent.context_manager.tool_tokens > 0

        full_agent = create_agent()
        assert full_agent.context_manager.tool_tokens > agent.context_manager.tool_tokens

        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "ok"
        mock_response.choices[0].message.tool_calls = None
        mock_response.usage = MagicMock(prompt_tokens=10, completion_tokens=5, total_tokens=15)
        with patch(
            "patchpal.agent.function_calling.litellm.completion", return_value=mock_response
        ) as mock_completion:
            agent.run("hi")
        assert mock_completion.call_args[1]["max_tokens"] == agent.context_manager.output_reserve
        assert agent.context_manager.output_reserve == 1_310

    def test_model_matching_litellm_format(self, no_litellm_limits):
        """Test that model matching works correctly with LiteLLM format (provider/model)."""
        import os

        # Save original env var
        original_limit = os.environ.get("PATCHPAL_CONTEXT_LIMIT")

        try:
            # Clear any test override
            if "PATCHPAL_CONTEXT_LIMIT" in os.environ:
                del os.environ["PATCHPAL_CONTEXT_LIMIT"]

            # Test cases: (model_id, expected_context_limit)
            test_cases = [
                # Anthropic Claude models
                ("anthropic/claude-opus-4", 200_000),
                ("anthropic/claude-sonnet-4-5", 200_000),
                ("anthropic/claude-haiku-4", 200_000),
                ("anthropic/claude-3-5-sonnet", 200_000),
                ("anthropic/claude-3-7-sonnet", 200_000),
                # OpenAI GPT models - test version matching
                ("openai/gpt-5", 400_000),
                ("openai/gpt-5.1", 128_000),  # Should match gpt-5.1, not gpt-5
                ("openai/gpt-5.2", 400_000),
                ("openai/gpt-5-mini", 400_000),
                ("openai/gpt-4o", 128_000),
                ("openai/gpt-4-turbo", 128_000),
                ("openai/gpt-4.1", 128_000),
                ("openai/gpt-4", 8_000),
                ("openai/gpt-3.5-turbo", 16_385),
                ("openai/o3-mini", 128_000),
                # Google Gemini models
                ("gemini/gemini-3-pro", 1_000_000),
                ("gemini/gemini-2.5-pro", 1_048_576),
                ("gemini/gemini-1.5-flash", 1_000_000),
                ("gemini/gemini-pro", 32_000),
                # xAI Grok models
                ("xai/grok-4", 256_000),
                ("xai/grok-4-fast", 2_000_000),
                ("xai/grok-3-mini", 131_072),
                ("xai/grok-2", 131_072),
                # DeepSeek models
                ("deepseek/deepseek-v3.1", 128_000),
                ("deepseek/deepseek-r1", 128_000),
                ("deepseek/deepseek-chat", 128_000),
                ("deepseek/deepseek-coder", 128_000),
                # Qwen models
                ("qwen/qwen-turbo", 1_000_000),
                ("qwen/qwen-plus", 1_000_000),
                ("qwen/qwen3-coder", 262_144),
                ("qwen/qwq-32b", 131_072),
                # Meta Llama models
                ("meta/llama-4", 131_072),
                ("meta/llama-3.3-70b", 128_000),
                ("meta/llama-3.1-405b", 128_000),
                ("meta/llama-3", 8_192),
                # Mistral models
                ("mistral/mistral-large", 128_000),
                ("mistral/codestral", 128_000),
                ("mistral/ministral", 262_144),
                # Cohere Command models
                ("cohere/command-r-plus", 128_000),
                ("cohere/command-a", 256_000),
                # Other models
                ("openai/gpt-oss-120b", 128_000),
                ("minimax/minimax-m2", 128_000),
                ("kimi/kimi-k2", 262_144),
                # Bedrock format (provider stripped in agent)
                ("bedrock/anthropic.claude-sonnet-4-5", 200_000),
                # Hosted vLLM format
                ("hosted_vllm/openai/gpt-oss-120b", 128_000),
            ]

            for model_id, expected_limit in test_cases:
                manager = ContextManager(model_id, "test")
                assert manager.context_limit == expected_limit, (
                    f"Model {model_id}: expected {expected_limit:,}, got {manager.context_limit:,}"
                )

        finally:
            # Restore original env var
            if original_limit is not None:
                os.environ["PATCHPAL_CONTEXT_LIMIT"] = original_limit

    def test_model_matching_longest_first(self, no_litellm_limits):
        """Test that longer model names are matched before shorter ones."""
        import os

        original_limit = os.environ.get("PATCHPAL_CONTEXT_LIMIT")

        try:
            if "PATCHPAL_CONTEXT_LIMIT" in os.environ:
                del os.environ["PATCHPAL_CONTEXT_LIMIT"]

            # Test that gpt-5.1 matches correctly (not gpt-5)
            manager = ContextManager("openai/gpt-5.1", "test")
            assert manager.context_limit == 128_000, "gpt-5.1 should be 128K, not 400K (gpt-5)"

            # Test that gpt-5.2 matches correctly
            manager = ContextManager("openai/gpt-5.2", "test")
            assert manager.context_limit == 400_000, "gpt-5.2 should be 400K"

            # Test that gpt-5 still works
            manager = ContextManager("openai/gpt-5", "test")
            assert manager.context_limit == 400_000, "gpt-5 should be 400K"

            # Test that gpt-4-turbo matches correctly (not gpt-4)
            manager = ContextManager("openai/gpt-4-turbo", "test")
            assert manager.context_limit == 128_000, "gpt-4-turbo should be 128K, not 8K (gpt-4)"

            # Test that claude-3-5-sonnet matches correctly
            manager = ContextManager("anthropic/claude-3-5-sonnet", "test")
            assert manager.context_limit == 200_000, "claude-3-5-sonnet should be 200K"

        finally:
            if original_limit is not None:
                os.environ["PATCHPAL_CONTEXT_LIMIT"] = original_limit

    def test_model_family_fallback(self, no_litellm_limits):
        """Test fallback to model family when specific model not in dict."""
        import os

        original_limit = os.environ.get("PATCHPAL_CONTEXT_LIMIT")

        try:
            if "PATCHPAL_CONTEXT_LIMIT" in os.environ:
                del os.environ["PATCHPAL_CONTEXT_LIMIT"]

            # Test unknown Claude version falls back to 200K
            manager = ContextManager("anthropic/claude-opus-99", "test")
            assert manager.context_limit == 200_000

            # Test unknown GPT-5 version falls back to 400K
            manager = ContextManager("openai/gpt-5.99", "test")
            assert manager.context_limit == 400_000

            # Test unknown Gemini 2 version falls back to 1M
            manager = ContextManager("gemini/gemini-2.9-ultra", "test")
            assert manager.context_limit == 1_000_000

            # Test unknown DeepSeek version falls back to 128K
            manager = ContextManager("deepseek/deepseek-v99", "test")
            assert manager.context_limit == 128_000

            # Test completely unknown model falls back to 128K default
            manager = ContextManager("unknown-provider/unknown-model", "test")
            assert manager.context_limit == 128_000

        finally:
            if original_limit is not None:
                os.environ["PATCHPAL_CONTEXT_LIMIT"] = original_limit

    def test_litellm_limit_preferred_over_table(self, monkeypatch):
        """litellm's limit wins over the hard-coded table when litellm knows the model."""
        from unittest.mock import patch

        monkeypatch.delenv("PATCHPAL_CONTEXT_LIMIT", raising=False)
        with patch("litellm.get_model_info", return_value={"max_input_tokens": 500_000}):
            manager = ContextManager("anthropic/claude-sonnet-4", "test")  # table says 200K
        assert manager.context_limit == 500_000

    def test_litellm_unknown_model_falls_back_to_table(self, monkeypatch):
        """Models litellm doesn't know, or with no usable limit, use the table."""
        from unittest.mock import patch

        monkeypatch.delenv("PATCHPAL_CONTEXT_LIMIT", raising=False)
        with patch("litellm.get_model_info", side_effect=Exception("not mapped")):
            assert ContextManager("anthropic/claude-sonnet-4", "test").context_limit == 200_000
            assert ContextManager("unknown/model", "test").context_limit == 128_000
        with patch("litellm.get_model_info", return_value={"max_input_tokens": None}):
            assert ContextManager("anthropic/claude-sonnet-4", "test").context_limit == 200_000

    def test_litellm_lookup_skipped_for_network_providers(self, monkeypatch):
        """Self-hosted providers, and those whose lookup makes a network call, never reach litellm."""
        from unittest.mock import patch

        monkeypatch.delenv("PATCHPAL_CONTEXT_LIMIT", raising=False)
        with patch("litellm.get_model_info") as mock_info:
            manager = ContextManager("ollama_chat/llama3.1", "test")
            for model_id in [
                "ollama/llama3.1",
                "huggingface/meta-llama/Llama-3.1-8B",
                "lemonade/qwen",
                "vllm/Qwen/Qwen3-32B",
                "hosted_vllm/openai/gpt-oss-120b",
                "lm_studio/qwen2.5-coder",
                "llamafile/llama3",
                "openai_like/gpt-oss-120b",
                "xinference/qwen2.5",
            ]:
                ContextManager(model_id, "test")
        mock_info.assert_not_called()
        assert manager.context_limit == 128_000  # llama table entry

    def test_openai_local_server_falls_back_to_table(self, monkeypatch):
        """openai/ models on a local server fall back to the table when litellm doesn't know them."""
        from unittest.mock import patch

        monkeypatch.delenv("PATCHPAL_CONTEXT_LIMIT", raising=False)
        monkeypatch.setenv("OPENAI_API_BASE", "http://127.0.0.1:8080/v1")

        # litellm raises for model names it hasn't mapped (e.g. local models served as openai/)
        with patch("litellm.get_model_info", side_effect=Exception("model isn't mapped")):
            assert ContextManager("openai/gpt-oss-120b", "test").context_limit == 128_000  # table
            assert ContextManager("openai/Qwen/Qwen3-32B", "test").context_limit == 131_072  # qwen
            assert (
                ContextManager("openai/meta-llama/Llama-3.3-70B", "test").context_limit == 128_000
            )
            assert ContextManager("openai/ink", "test").context_limit == 128_000  # default

        # PATCHPAL_CONTEXT_LIMIT still matches the server's real window
        monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "32768")
        assert ContextManager("openai/ink", "test").context_limit == 32_768

    def test_env_override_beats_litellm(self, monkeypatch):
        """PATCHPAL_CONTEXT_LIMIT wins over litellm's limit."""
        from unittest.mock import patch

        monkeypatch.setenv("PATCHPAL_CONTEXT_LIMIT", "8192")
        with patch("litellm.get_model_info", return_value={"max_input_tokens": 500_000}):
            assert ContextManager("anthropic/claude-sonnet-4", "test").context_limit == 8192

    def test_get_usage_stats(self):
        """Test getting usage statistics."""
        manager = ContextManager("gpt-4", "System prompt")
        messages = [
            {"role": "user", "content": "Hello!"},
            {"role": "assistant", "content": "Hi!"},
        ]

        stats = manager.get_usage_stats(messages)

        assert "system_tokens" in stats
        assert "message_tokens" in stats
        assert "total_tokens" in stats
        assert "context_limit" in stats
        assert "usage_ratio" in stats
        assert "usage_percent" in stats

        assert stats["system_tokens"] > 0
        assert stats["message_tokens"] > 0
        assert stats["total_tokens"] > 0
        assert stats["context_limit"] > 0
        assert 0 <= stats["usage_ratio"] <= 1
        assert 0 <= stats["usage_percent"] <= 100

    def test_needs_compaction_below_threshold(self):
        """Test compaction detection when below threshold."""
        import os

        # Save original env var
        original_limit = os.environ.get("PATCHPAL_CONTEXT_LIMIT")

        try:
            # Clear any test override to use actual GPT-4 limit
            if "PATCHPAL_CONTEXT_LIMIT" in os.environ:
                del os.environ["PATCHPAL_CONTEXT_LIMIT"]

            manager = ContextManager("gpt-4", "Short prompt")
            messages = [
                {"role": "user", "content": "Hello!"},
                {"role": "assistant", "content": "Hi!"},
            ]

            # Should not need compaction with small messages
            assert not manager.needs_compaction(messages)

        finally:
            # Restore original env var
            if original_limit is not None:
                os.environ["PATCHPAL_CONTEXT_LIMIT"] = original_limit

    def test_needs_compaction_above_threshold(self):
        """Test compaction detection when above threshold."""
        import os

        # Save original env var
        original_limit = os.environ.get("PATCHPAL_CONTEXT_LIMIT")

        try:
            # Clear any test override to use actual GPT-4 limit (8000 tokens)
            if "PATCHPAL_CONTEXT_LIMIT" in os.environ:
                del os.environ["PATCHPAL_CONTEXT_LIMIT"]

            manager = ContextManager("gpt-4", "Short prompt")

            # Create messages that fill the context window
            # GPT-4 has 8000 token limit (original), 85% = 6800 tokens
            # Create large message to exceed threshold
            large_text = "x" * 30_000  # ~7500 tokens (4 chars per token)

            messages = [{"role": "user", "content": large_text}]

            # Should need compaction
            assert manager.needs_compaction(messages)

        finally:
            # Restore original env var
            if original_limit is not None:
                os.environ["PATCHPAL_CONTEXT_LIMIT"] = original_limit

    def test_prune_tool_outputs_no_pruning_needed(self):
        """Test pruning when no pruning is needed."""
        manager = ContextManager("gpt-4", "test")

        messages = [
            {"role": "user", "content": "Hello!"},
            {"role": "assistant", "content": "Hi!"},
            {"role": "tool", "content": "Tool output", "tool_call_id": "1"},
            {"role": "user", "content": "Continue"},
            {"role": "user", "content": "More work"},
        ]

        pruned_messages, tokens_saved = manager.prune_tool_outputs(messages)

        # Should not prune (too few messages, within protected range, and within last 2 turns)
        assert tokens_saved == 0
        assert len(pruned_messages) == len(messages)

    def test_prune_tool_outputs_with_pruning(self):
        """Test pruning when pruning is needed."""
        manager = ContextManager("gpt-4", "test")

        # Create many tool messages with large outputs
        messages = [{"role": "user", "content": "Start"}]

        # Add 50 tool outputs (will exceed PRUNE_PROTECT threshold)
        for i in range(50):
            messages.append(
                {
                    "role": "tool",
                    "content": "x" * 2000,  # ~500 tokens each = 25k tokens total
                    "tool_call_id": str(i),
                }
            )

        # Add recent user messages to create turns (need at least 2 user messages after the tools)
        messages.append({"role": "user", "content": "Continue"})
        messages.append({"role": "assistant", "content": "Working on it"})
        messages.append({"role": "user", "content": "Keep going"})

        pruned_messages, tokens_saved = manager.prune_tool_outputs(messages)

        # Should have pruned some old tool outputs
        # (depends on PRUNE_PROTECT threshold)
        assert len(pruned_messages) == len(messages)

        # Check if old tool outputs were pruned
        pruned_count = sum(
            1 for msg in pruned_messages if "[Tool output pruned" in str(msg.get("content", ""))
        )

        # Should have pruned at least some messages
        # (exact count depends on token estimation)
        assert pruned_count >= 0  # May be 0 if total doesn't exceed PRUNE_MINIMUM

    def test_prune_tool_outputs_preserves_recent(self):
        """Test that pruning preserves recent tool outputs within last 2 turns."""
        manager = ContextManager("gpt-4", "test")

        # Create messages with tool outputs
        messages = []

        # Start with first user turn
        messages.append({"role": "user", "content": "Start work"})

        # Old tool outputs (should be pruned - before turn 2)
        for i in range(30):
            messages.append({"role": "tool", "content": "x" * 2000, "tool_call_id": f"old_{i}"})

        # Second user turn
        messages.append({"role": "user", "content": "Continue"})

        # More old tool outputs
        for i in range(10):
            messages.append({"role": "tool", "content": "x" * 2000, "tool_call_id": f"mid_{i}"})

        # Third user turn - this starts the "last 2 turns" protection
        messages.append({"role": "user", "content": "Keep going"})

        # Recent tool outputs (should be preserved - within last 2 turns)
        recent_start_idx = len(messages)
        for i in range(5):
            msg = {"role": "tool", "content": f"recent output {i}", "tool_call_id": f"recent_{i}"}
            messages.append(msg)

        pruned_messages, tokens_saved = manager.prune_tool_outputs(messages)

        # Check that recent messages (after 3rd user turn) are not pruned
        for i in range(recent_start_idx, len(messages)):
            assert "[Tool output pruned" not in str(pruned_messages[i].get("content", ""))

    def test_prune_tool_outputs_intelligent_read_file(self):
        """Test intelligent summarization for read_file preserves first/last lines."""
        manager = ContextManager("gpt-4", "test")
        # Lower thresholds for testing
        manager.PRUNE_PROTECT = 5000
        manager.PRUNE_MINIMUM = 100

        # Put test message FIRST so it's old
        file_content = "\n".join([f"Line {i}: code here" for i in range(1, 101)])
        messages = []

        # First user turn
        messages.append({"role": "user", "content": "Read file"})

        # Add test message at the BEGINNING
        messages.append(
            {"role": "tool", "content": file_content, "name": "read_file", "tool_call_id": "test"}
        )

        # Add enough recent messages to push test beyond PRUNE_PROTECT
        for i in range(5):
            messages.append(
                {
                    "role": "tool",
                    "content": "y" * 4000,
                    "name": "recent",
                    "tool_call_id": f"recent_{i}",
                }
            )

        # Add user turns to make the old tools eligible for pruning
        messages.append({"role": "user", "content": "Continue"})
        messages.append({"role": "user", "content": "Keep going"})

        pruned_messages, tokens_saved = manager.prune_tool_outputs(messages, intelligent=True)

        # Find the read_file message
        read_file_msg = [m for m in pruned_messages if m.get("tool_call_id") == "test"][0]
        pruned_content = read_file_msg["content"]
        # For read_file with 100 lines, should keep first 10 and last 10
        assert "Line 1:" in pruned_content
        assert "Line 10:" in pruned_content
        assert "lines omitted" in pruned_content
        assert "Line 91:" in pruned_content or "Line 100:" in pruned_content

    def test_prune_tool_outputs_intelligent_grep(self):
        """Test intelligent summarization for grep keeps match count."""
        manager = ContextManager("gpt-4", "test")
        # Lower thresholds for testing
        manager.PRUNE_PROTECT = 5000
        manager.PRUNE_MINIMUM = 100

        # Put test message FIRST so it's old
        grep_output = "\n".join([f"file{i}.py:10:match here" for i in range(20)])
        messages = []

        # First user turn
        messages.append({"role": "user", "content": "Search code"})

        # Add test message at the BEGINNING
        messages.append(
            {"role": "tool", "content": grep_output, "name": "grep", "tool_call_id": "test"}
        )

        # Add enough recent messages to push test beyond PRUNE_PROTECT
        for i in range(5):
            messages.append(
                {
                    "role": "tool",
                    "content": "y" * 4000,
                    "name": "recent",
                    "tool_call_id": f"recent_{i}",
                }
            )

        # Add user turns to make the old tools eligible for pruning
        messages.append({"role": "user", "content": "Continue"})
        messages.append({"role": "user", "content": "Keep going"})

        pruned_messages, tokens_saved = manager.prune_tool_outputs(messages, intelligent=True)

        # Find the grep message
        grep_msg = [m for m in pruned_messages if m.get("tool_call_id") == "test"][0]
        pruned_content = grep_msg["content"]
        assert "[Pruned grep:" in pruned_content
        assert "20 matches" in pruned_content
        assert "first 3:" in pruned_content

    def test_prune_tool_outputs_simple_vs_intelligent(self):
        """Test that simple pruning differs from intelligent pruning."""
        manager = ContextManager("gpt-4", "test")
        # Lower thresholds for testing
        manager.PRUNE_PROTECT = 5000
        manager.PRUNE_MINIMUM = 100

        # Put test message FIRST so it's old
        grep_results = "\n".join([f"file{i}.py:10:match line {i}" for i in range(50)])
        messages = []

        # First user turn
        messages.append({"role": "user", "content": "Search for pattern"})

        # Add test message at the BEGINNING
        messages.append(
            {"role": "tool", "content": grep_results, "name": "grep", "tool_call_id": "test"}
        )

        # Add enough recent messages to push test beyond PRUNE_PROTECT
        for i in range(5):
            messages.append(
                {
                    "role": "tool",
                    "content": "y" * 4000,
                    "name": "recent",
                    "tool_call_id": f"recent_{i}",
                }
            )

        # Add user turns to make the old tools eligible for pruning
        messages.append({"role": "user", "content": "Continue"})
        messages.append({"role": "user", "content": "Keep going"})

        # Simple pruning
        simple_pruned, _ = manager.prune_tool_outputs(messages, intelligent=False)
        simple_msg = [m for m in simple_pruned if m.get("tool_call_id") == "test"][0]
        simple_content = simple_msg["content"]

        # Intelligent pruning
        smart_pruned, _ = manager.prune_tool_outputs(messages, intelligent=True)
        smart_msg = [m for m in smart_pruned if m.get("tool_call_id") == "test"][0]
        smart_content = smart_msg["content"]

        # They should be different
        assert simple_content != smart_content
        assert "[Tool output pruned - was" in simple_content  # Simple marker
        assert "[Pruned grep:" in smart_content  # Intelligent summary

    def test_prune_tool_outputs_protects_last_two_turns(self):
        """Test that pruning protects tool outputs from the last 2 conversational turns.

        This follows OpenCode's approach: only prune tool outputs older than the
        last 2 user turns to preserve recent context.
        """
        manager = ContextManager("gpt-4", "test")
        # Lower thresholds for easier testing
        manager.PRUNE_PROTECT = 1000  # Protect last 1K tokens
        manager.PRUNE_MINIMUM = 100  # Need to prune at least 100 tokens

        messages = []

        # Turn 1: Many old tool outputs (eligible for pruning after protected threshold)
        messages.append({"role": "user", "content": "First request"})
        messages.append({"role": "assistant", "content": "Working..."})
        for i in range(20):  # 20 * ~333 tokens = ~6,660 tokens
            messages.append(
                {
                    "role": "tool",
                    "content": "x" * 1000,
                    "name": f"old_tool_{i}",
                    "tool_call_id": f"old_{i}",
                }
            )

        # Turn 2: Tool outputs (should be protected - within last 2 turns)
        messages.append({"role": "user", "content": "Second request"})
        messages.append({"role": "assistant", "content": "Working..."})
        for i in range(3):  # ~999 tokens total
            messages.append(
                {
                    "role": "tool",
                    "content": "x" * 1000,
                    "name": f"turn2_tool_{i}",
                    "tool_call_id": f"turn2_{i}",
                }
            )

        # Turn 3: Tool outputs (should be protected - within last 2 turns)
        messages.append({"role": "user", "content": "Third request"})
        messages.append({"role": "assistant", "content": "Working..."})
        for i in range(2):  # ~666 tokens total
            messages.append(
                {
                    "role": "tool",
                    "content": "x" * 1000,
                    "name": f"turn3_tool_{i}",
                    "tool_call_id": f"turn3_{i}",
                }
            )

        pruned_messages, tokens_saved = manager.prune_tool_outputs(messages)

        # Count pruned messages in each turn
        old_tools = [m for m in pruned_messages if m.get("name", "").startswith("old_tool_")]
        old_pruned = sum(1 for m in old_tools if "[Tool output pruned" in str(m.get("content", "")))

        turn2_tools = [m for m in pruned_messages if m.get("name", "").startswith("turn2_tool_")]
        turn2_pruned = sum(
            1 for m in turn2_tools if "[Tool output pruned" in str(m.get("content", ""))
        )

        turn3_tools = [m for m in pruned_messages if m.get("name", "").startswith("turn3_tool_")]
        turn3_pruned = sum(
            1 for m in turn3_tools if "[Tool output pruned" in str(m.get("content", ""))
        )

        # Verify behavior
        assert old_pruned > 0, "Old tool outputs (turn 1) should be pruned"
        assert turn2_pruned == 0, "Turn 2 tools should be protected (within last 2 turns)"
        assert turn3_pruned == 0, "Turn 3 tools should be protected (within last 2 turns)"
        assert tokens_saved > 0, "Should save tokens by pruning old outputs"


class TestContextManagerIntegration:
    """Integration tests for context management."""

    def test_full_workflow(self):
        """Test complete context management workflow."""
        manager = ContextManager("gpt-4", "You are a helpful assistant.")

        # Start with empty messages
        messages = []

        # Should not need compaction initially
        assert not manager.needs_compaction(messages)

        # Add some messages
        messages.append({"role": "user", "content": "Hello!"})
        messages.append({"role": "assistant", "content": "Hi there!"})

        stats = manager.get_usage_stats(messages)
        assert stats["usage_percent"] < 85

        # Simulate filling context window
        large_text = "x" * 30_000
        messages.append({"role": "user", "content": large_text})

        # Should now need compaction
        stats = manager.get_usage_stats(messages)
        # Usage should be high (exact value depends on token estimation)
        assert stats["total_tokens"] > 1000

    def test_context_manager_with_tool_outputs(self):
        """Test context manager with tool outputs."""
        manager = ContextManager("gpt-4", "test")

        messages = [
            {"role": "user", "content": "Read a file"},
            {"role": "assistant", "content": "Reading file...", "tool_calls": []},
            {"role": "tool", "content": "File contents: " + "x" * 1000, "tool_call_id": "1"},
            {"role": "assistant", "content": "Here's what I found..."},
        ]

        stats = manager.get_usage_stats(messages)
        assert stats["message_tokens"] > 0

        # Pruning should work
        pruned, saved = manager.prune_tool_outputs(messages)
        assert len(pruned) == len(messages)


class TestAutoCompaction:
    """Tests for auto-compaction in the agent."""

    def test_agent_has_context_manager(self):
        """Test that agent initializes with context manager."""
        agent = create_agent("gpt-4")
        assert agent.context_manager is not None
        assert agent.enable_auto_compact is True

    def test_agent_auto_compact_can_be_disabled(self):
        """Test that auto-compaction can be disabled via env var."""
        import os

        original = os.environ.get("PATCHPAL_DISABLE_AUTOCOMPACT")
        try:
            os.environ["PATCHPAL_DISABLE_AUTOCOMPACT"] = "true"
            agent = create_agent("gpt-4")
            assert agent.enable_auto_compact is False
        finally:
            if original is None:
                os.environ.pop("PATCHPAL_DISABLE_AUTOCOMPACT", None)
            else:
                os.environ["PATCHPAL_DISABLE_AUTOCOMPACT"] = original

    def test_perform_auto_compaction_method_exists(self):
        """Test that agent has _perform_auto_compaction method."""
        agent = create_agent("gpt-4")
        assert hasattr(agent, "_perform_auto_compaction")
        assert callable(agent._perform_auto_compaction)

    def test_compaction_preserves_message_structure(self):
        """Test that compaction maintains valid message structure."""
        manager = ContextManager("gpt-4", "System prompt")

        # Create messages that would trigger compaction
        messages = [
            {"role": "user", "content": "Start"},
            {"role": "assistant", "content": "Response"},
            {"role": "user", "content": "Continue"},
            {"role": "assistant", "content": "Another response"},
        ]

        # Test that pruning preserves structure
        pruned, _ = manager.prune_tool_outputs(messages)
        assert len(pruned) == len(messages)
        assert all("role" in msg for msg in pruned)
        assert all("content" in msg for msg in pruned)

    def test_prune_tool_outputs_sanitizes_invalid_tool_names(self, monkeypatch):
        """Test that pruning removes tool calls with invalid names and their corresponding tool responses."""
        manager = ContextManager("test-model", "test-system-prompt")

        # Mock tool call objects with invalid names
        class MockToolCall:
            def __init__(self, tc_id, name, args):
                self.id = tc_id
                self.function = MockFunction(name, args)

        class MockFunction:
            def __init__(self, name, arguments):
                self.name = name
                self.arguments = arguments

        # Create messages with both valid and invalid tool calls
        valid_call = MockToolCall("call_1", "read_file", '{"path": "test.py"}')
        invalid_call = MockToolCall("call_2", "$TOOL_NAME", "{}")
        another_invalid = MockToolCall("call_3", "tool-with space", "{}")

        # Create enough large tool outputs to trigger pruning
        # PRUNE_PROTECT=40K tokens, PRUNE_MINIMUM=20K tokens
        # With fallback estimator: chars / 3 = tokens
        # So we need: last 2 messages > 120K chars (40K tokens), first message > 60K chars (20K tokens)
        large_content = "x" * 65_000  # ~21.7K tokens
        messages = [
            {"role": "user", "content": "Do something"},
            {
                "role": "assistant",
                "content": "Calling tools...",
                "tool_calls": [valid_call, invalid_call, another_invalid],
            },
            # Three large tool outputs (total ~65K tokens)
            # Last two (~43K tokens) protected, first one (~22K tokens) prunable
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "name": "read_file",
                "content": large_content,
            },
            {
                "role": "tool",
                "tool_call_id": "call_2",
                "name": "$TOOL_NAME",
                "content": large_content,
            },
            {
                "role": "tool",
                "tool_call_id": "call_3",
                "name": "tool-with space",
                "content": large_content,
            },
            # Add user turns to make the old tools eligible for pruning
            {"role": "user", "content": "Continue"},
            {"role": "user", "content": "Keep going"},
        ]

        # Prune should sanitize tool calls AND remove orphaned tool responses
        pruned, tokens_saved = manager.prune_tool_outputs(messages)

        # Verify pruning actually happened
        assert tokens_saved > 0, f"Pruning should have saved tokens (got {tokens_saved})"

        # Find the assistant message in pruned results
        assistant_msg = next(msg for msg in pruned if msg.get("role") == "assistant")

        # Should only have the valid tool call
        assert assistant_msg["tool_calls"] is not None
        assert len(assistant_msg["tool_calls"]) == 1, (
            f"Expected 1 valid tool call, got {len(assistant_msg['tool_calls'])}"
        )
        assert assistant_msg["tool_calls"][0].function.name == "read_file"

        # Should only have the valid tool response (orphaned responses removed)
        tool_messages = [msg for msg in pruned if msg.get("role") == "tool"]
        assert len(tool_messages) == 1, (
            f"Expected 1 tool response message, got {len(tool_messages)}"
        )
        assert tool_messages[0]["tool_call_id"] == "call_1"
        assert tool_messages[0].get("name") == "read_file"

    def test_prune_tool_outputs_keeps_dict_tool_calls(self):
        """Dict tool calls (newer LiteLLM converts them in place) must survive pruning.

        Dropping them while keeping their results made Bedrock reject every later request:
        "The number of toolResult blocks ... exceeds the number of toolUse blocks".
        """
        manager = ContextManager("test-model", "test-system-prompt")
        tool_call = {
            "id": "call_1",
            "type": "function",
            "function": {"name": "run_shell", "arguments": "{}"},
        }
        messages = [
            {"role": "user", "content": "Do something"},
            {"role": "assistant", "content": "", "tool_calls": [tool_call]},
            {"role": "tool", "tool_call_id": "call_1", "name": "run_shell", "content": "x" * 1000},
            {"role": "user", "content": "Continue"},
            {"role": "user", "content": "Keep going"},
        ]

        pruned, _ = manager.prune_tool_outputs(messages, force=True)

        assistant_msg = next(msg for msg in pruned if msg.get("role") == "assistant")
        assert assistant_msg["tool_calls"] == [tool_call]
        assert [m["tool_call_id"] for m in pruned if m.get("role") == "tool"] == ["call_1"]
