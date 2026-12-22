"""Context window management and token estimation."""

import json
from datetime import datetime
from typing import Any, Callable, Dict, List, Tuple

from patchpal.config import config


class TokenEstimator:
    """Estimate tokens in messages for context management.

    Uses character-based estimation (~3 chars per token) as a fallback when
    actual token counts from API responses are not available. This works reliably
    for all models without requiring network access or external dependencies.
    """

    def __init__(self, model_id: str):
        self.model_id = model_id
        # Character-based estimation is used as fallback (primary: actual API token counts)
        self._encoder = None

    def _get_encoder(self):
        """Get appropriate tokenizer based on model.

        NOTE: This method is deprecated and always returns None.
        Character-based estimation is used as fallback when actual API token counts unavailable.
        """
        return None

    def estimate_tokens(self, text: str) -> int:
        """Estimate tokens in text using character-based heuristic.

        Uses ~3 chars per token which is accurate for code-heavy content
        and works reliably without requiring network access for tokenizer data.

        Args:
            text: Text to estimate tokens for

        Returns:
            Estimated token count
        """
        if not text:
            return 0

        # Character-based estimation: ~3 chars per token
        # This is more accurate than 4 chars/token for technical content
        # and works reliably for all models without network dependencies
        return len(str(text)) // 3

    def estimate_message_tokens(self, message: Dict[str, Any]) -> int:
        """Estimate tokens in a single message.

        Args:
            message: Message dict with role, content, tool_calls, etc.

        Returns:
            Estimated token count
        """
        tokens = 0

        # Role and content
        if "role" in message:
            tokens += 4  # Role overhead

        if "content" in message and message["content"]:
            content = message["content"]

            # Handle multimodal content (list of content blocks)
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict):
                        if block.get("type") == "text":
                            # Text content
                            tokens += self.estimate_tokens(str(block.get("text", "")))
                        elif block.get("type") in ("image_url", "file"):
                            # Image (or attached document, e.g. a PDF for OpenAI) - vision
                            # models charge varying amounts depending on:
                            # - Image dimensions (larger = more tokens)
                            # - Detail level (low/high/auto)
                            # - Provider (OpenAI: 765-2,298, Anthropic/others: similar)
                            # Use 1200 tokens as conservative cross-provider estimate
                            # Reference: oh-my-pi uses same value for reliable context management
                            tokens += 1200
                    else:
                        # Fallback for unexpected structure
                        tokens += self.estimate_tokens(str(block))
            else:
                # Regular text content
                tokens += self.estimate_tokens(str(content))

        # Tool calls
        if message.get("tool_calls"):
            for tool_call in message["tool_calls"]:
                tokens += 10  # Tool call overhead
                if hasattr(tool_call, "function"):
                    tokens += self.estimate_tokens(tool_call.function.name)
                    tokens += self.estimate_tokens(tool_call.function.arguments)

        # Tool call ID
        if message.get("tool_call_id"):
            tokens += 5

        # Name field
        if message.get("name"):
            tokens += self.estimate_tokens(message["name"])

        # Reasoning fields (for reasoning models like gpt-oss)
        # These are passed back to the API by LiteLLM and count as input tokens
        reasoning_fields = ["reasoning_content", "reasoning", "reasoning_text"]
        for field in reasoning_fields:
            if message.get(field):
                tokens += self.estimate_tokens(str(message[field]))

        # Thinking blocks (for Anthropic extended thinking)
        # These are also passed back to the API and count as input tokens
        if message.get("thinking_blocks"):
            for block in message["thinking_blocks"]:
                if isinstance(block, dict) and block.get("thinking"):
                    tokens += self.estimate_tokens(str(block["thinking"]))

        return tokens

    def estimate_messages_tokens(self, messages: List[Dict[str, Any]]) -> int:
        """Estimate tokens in a list of messages.

        Args:
            messages: List of message dicts

        Returns:
            Total estimated token count
        """
        return sum(self.estimate_message_tokens(msg) for msg in messages)


class ContextManager:
    """Manage context window with auto-compaction and pruning."""

    # OpenCode-inspired thresholds - configurable via environment variables
    PRUNE_PROTECT = config.PRUNE_PROTECT  # Keep last 40k tokens of tool outputs
    PRUNE_MINIMUM = config.PRUNE_MINIMUM  # Minimum tokens to prune to make it worthwhile
    COMPACT_THRESHOLD = (
        config.COMPACT_THRESHOLD
    )  # Compact at PATCHPAL_COMPACT_THRESHOLD (default: 80% capacity)
    ENABLE_PROACTIVE_PRUNING = (
        config.PROACTIVE_PRUNING
    )  # Proactively prune after tool calls when outputs exceed PRUNE_PROTECT (default: true)

    # Model context limits (tokens)
    # From OpenCode's models.dev data - see https://models.dev/api.json
    MODEL_LIMITS = {
        # Anthropic Claude models
        "claude-opus-4": 200_000,
        "claude-sonnet-5-5": 1_000_000,
        "claude-sonnet-4": 200_000,
        "claude-haiku-4": 200_000,
        "claude-3-5-sonnet": 200_000,
        "claude-3-5-haiku": 200_000,
        "claude-3-7-sonnet": 200_000,
        "claude-sonnet": 200_000,
        "claude-opus": 200_000,
        "claude-haiku": 200_000,
        # OpenAI GPT models
        "gpt-5": 400_000,
        "gpt-5.1": 128_000,
        "gpt-5.2": 400_000,
        "gpt-5-mini": 400_000,
        "gpt-5-nano": 400_000,
        "gpt-4o": 128_000,
        "gpt-4-turbo": 128_000,
        "gpt-4.1": 128_000,
        "gpt-4": 8_000,
        "gpt-3.5-turbo": 16_385,
        "o3": 128_000,
        "o3-mini": 128_000,
        "o4-mini": 128_000,
        # Google Gemini models
        "gemini-3-pro": 1_000_000,
        "gemini-3-flash": 1_048_576,
        "gemini-2.5-pro": 1_048_576,
        "gemini-2.5-flash": 1_048_576,
        "gemini-2.0-flash": 1_000_000,
        "gemini-1.5-pro": 1_000_000,
        "gemini-1.5-flash": 1_000_000,
        "gemini-pro": 32_000,
        # xAI Grok models
        "grok-4": 256_000,
        "grok-4-fast": 2_000_000,
        "grok-3": 131_072,
        "grok-3-fast": 131_072,
        "grok-3-mini": 131_072,
        "grok-2": 131_072,
        "grok-code-fast": 256_000,
        # DeepSeek models
        "deepseek-v3": 128_000,
        "deepseek-v3.1": 128_000,
        "deepseek-r1": 128_000,
        "deepseek-chat": 128_000,
        "deepseek-coder": 128_000,
        "deepseek-reasoner": 128_000,
        # Qwen models
        "qwen-turbo": 1_000_000,
        "qwen-plus": 1_000_000,
        "qwen-max": 32_768,
        "qwen-flash": 1_000_000,
        "qwen3": 131_072,
        "qwen3-coder": 262_144,
        "qwen2.5": 131_072,
        "qwq": 131_072,
        "qvq": 131_072,
        # Meta Llama models
        "llama-4": 131_072,
        "llama-3.3": 128_000,
        "llama-3.2": 128_000,
        "llama-3.1": 128_000,
        "llama-3": 8_192,
        "llama-guard": 8_192,
        # Mistral models
        "mistral-large": 128_000,
        "mistral-small": 128_000,
        "codestral": 128_000,
        "ministral": 262_144,
        "devstral": 262_144,
        # Cohere models
        "command-r": 128_000,
        "command-r-plus": 128_000,
        "command-r7b": 128_000,
        "command-a": 256_000,
        # OpenAI open-source models
        "gpt-oss": 128_000,
        # MiniMax models
        "minimax": 128_000,
        # Kimi models
        "kimi": 262_144,
    }

    # Compaction prompt
    COMPACTION_PROMPT = """You are summarizing a coding session to continue it seamlessly.

Create a detailed summary of our conversation above. This summary will be the ONLY context
available when we continue, so include:

1. **What was accomplished**: Completed tasks and changes made
2. **Current state**: Files modified, their current status
3. **In progress**: What we're working on now
4. **Next steps**: Clear actions to take next
5. **Key decisions**: Important technical choices and why
6. **User preferences**: Any constraints or preferences mentioned

Be comprehensive but concise. The goal is to continue work seamlessly without losing context."""

    # Handoff compaction prompt for small context windows (see create_handoff).
    # Adapted from "You don't need long context" (arXiv:2611.05306, Appendix G): the best
    # compactions are briefs for the work yet to be done, not narratives of the history.
    HANDOFF_PROMPT = """Stop work. Write only a concise handoff note; do not call tools.

The conversation will be reset to the system prompt, the user's current request, and this note.
Files and the environment persist; anything else not in this note will be lost.

Record:
1. Objective - one line describing the result the user wants. If the latest user message
   refers to earlier discussion (e.g., "yes" or "do that"), spell out what it refers to.
2. User instructions and preferences - constraints, decisions, and preferences the user stated.
3. Established facts - exact paths, relevant symbols or commands, observed values, and
   important errors/output. Separate observations from unverified ideas.
4. Applied changes - each changed/created file, what changed, and whether it was verified.
5. Verification - exact checks run and their outcomes.
6. Dead ends - failed approaches that should not be repeated.
7. Remaining plan - outstanding steps in order, the immediate next action, and the
   condition for completion. If the request is already complete, say so.
8. Already read - files and line ranges already read, with what they contained, so they
   aren't re-read.

If needed output was truncated or omitted, give a narrow command to retrieve it.
Be brief: stay under {max_words} words. Do not repeat the request or this prompt."""

    def __init__(self, model_id: str, system_prompt: str):
        """Initialize context manager.

        Args:
            model_id: LiteLLM model identifier
            system_prompt: System prompt text
        """
        self.model_id = model_id
        self.system_prompt = system_prompt
        self.estimator = TokenEstimator(model_id)
        self.context_limit = self._get_context_limit()
        self.output_reserve = self._compute_output_reserve(self.context_limit)
        # Estimated tokens for tool schemas sent with each request (see set_tools)
        self.tool_tokens = 0

    @staticmethod
    def _compute_output_reserve(context_limit: int) -> int:
        """Reserve 16% of context for output (min 1K, max 32K).

        Small windows get a proportional reserve (e.g., 8K -> ~1.3K) instead of
        a fixed floor that would consume half the window.
        """
        return min(32_000, max(1_000, int(context_limit * 0.16)))

    def set_tools(self, tools: List[Dict[str, Any]]) -> None:
        """Record the tool schemas sent with each request so they count toward usage.

        Tool schemas are part of every prompt but aren't in the message history,
        so they must be estimated separately. This is approximate: providers may
        reformat schemas and add their own tool-use instructions.

        Args:
            tools: List of tool schemas (OpenAI function-calling format)
        """
        self.tool_tokens = self.estimator.estimate_tokens(json.dumps(tools, default=str))

    def set_context_limit(self, limit: int) -> None:
        """Update the context limit (e.g., after detecting the underlying model).

        Recomputes the output reserve so it stays consistent with the new limit.
        Ignored if PATCHPAL_CONTEXT_LIMIT is set, so the user override always wins.

        Args:
            limit: New context window size in tokens
        """
        if config.CONTEXT_LIMIT:
            try:
                int(config.CONTEXT_LIMIT)
                return  # Valid override in effect - don't replace it
            except ValueError:
                pass  # Invalid override is ignored elsewhere too
        self.context_limit = int(limit)
        self.output_reserve = self._compute_output_reserve(self.context_limit)

    # Providers that skip the litellm lookup and use the table and fallbacks instead:
    # - ollama, huggingface, lemonade: litellm's lookup makes a network call (local server
    #   or huggingface.co), which could block or fail on air-gapped setups.
    # - vllm, hosted_vllm, lm_studio, llamafile, openai_like, xinference: always self-hosted.
    #   The window is set by the server (e.g. vLLM's --max-model-len), so litellm's limit for
    #   the official model could be wrong. Set PATCHPAL_CONTEXT_LIMIT to match the server.
    # openai/ is not skipped, even with OPENAI_API_BASE set: it may be a proxy serving real
    # OpenAI models. Local model names under openai/ aren't in litellm's data, so they fall
    # through to the table and fallbacks anyway.
    _SKIP_LITELLM_PREFIXES = (
        "ollama/",
        "ollama_chat/",
        "huggingface/",
        "lemonade/",
        "vllm/",
        "hosted_vllm/",
        "lm_studio/",
        "llamafile/",
        "openai_like/",
        "xinference/",
    )

    def _get_litellm_context_limit(self) -> int | None:
        """Get the model's input token limit from litellm's model data.

        Returns:
            The limit in tokens, or None if litellm doesn't know the model
        """
        if self.model_id.lower().startswith(self._SKIP_LITELLM_PREFIXES):
            return None
        try:
            import litellm

            max_input = litellm.get_model_info(self.model_id).get("max_input_tokens")
        except Exception:
            return None  # Unknown model, or litellm not available
        if isinstance(max_input, (int, float)) and max_input > 0:
            return int(max_input)
        return None

    def _get_context_limit(self) -> int:
        """Get context limit for model.

        Order: PATCHPAL_CONTEXT_LIMIT override, then litellm's model data,
        then the MODEL_LIMITS table, then model-family fallbacks, then 128K.

        Returns:
            Context window size in tokens
        """
        # Allow override for testing
        override = config.CONTEXT_LIMIT
        if override:
            try:
                return int(override)
            except ValueError:
                pass  # Fall through to normal detection

        # Prefer litellm's model data, which knows new models without a table update
        litellm_limit = self._get_litellm_context_limit()
        if litellm_limit:
            return litellm_limit

        model_lower = self.model_id.lower()

        # Fall back to the hard-coded table for models litellm doesn't know
        # Try exact matches first (longest first to match more specific models)
        # Sort keys by length descending to match "gpt-5.1" before "gpt-5"
        for key in sorted(self.MODEL_LIMITS.keys(), key=len, reverse=True):
            if key in model_lower:
                return self.MODEL_LIMITS[key]

        # Check for model families (fallback for versions not explicitly listed)
        if "claude" in model_lower:
            return 200_000  # Modern Claude models
        elif "gpt-5" in model_lower:
            return 400_000  # GPT-5 family
        elif "gpt-4" in model_lower:
            return 128_000  # GPT-4 family
        elif "gpt-3.5" in model_lower or "gpt-3" in model_lower:
            return 16_385
        elif "gemini-3" in model_lower or "gemini-2" in model_lower or "gemini-1.5" in model_lower:
            return 1_000_000  # Modern Gemini models
        elif "gemini" in model_lower:
            return 32_000  # Older Gemini models
        elif "grok" in model_lower:
            return 131_072  # Grok models
        elif "deepseek" in model_lower:
            return 128_000  # DeepSeek models
        elif "qwen" in model_lower or "qwq" in model_lower or "qvq" in model_lower:
            return 131_072  # Qwen models
        elif "llama" in model_lower:
            return 128_000  # Llama models
        elif "mistral" in model_lower or "codestral" in model_lower or "ministral" in model_lower:
            return 128_000  # Mistral models
        elif "command" in model_lower:
            return 128_000  # Cohere Command models
        elif "kimi" in model_lower:
            return 262_144  # Kimi models
        elif "minimax" in model_lower:
            return 128_000  # MiniMax models

        # Default conservative limit for unknown models
        return 128_000

    def needs_compaction(
        self, messages: List[Dict[str, Any]], actual_prompt_tokens: int = None
    ) -> bool:
        """Check if context window needs compaction.

        ALWAYS estimates current messages to avoid staleness issues when predicting
        whether the NEXT API call will overflow. Using actual_prompt_tokens from a
        previous call can cause false negatives when large messages are added between
        the last API call and the compaction check.

        Example of staleness bug (fixed):
        - Previous API call: 120K tokens (60% usage)
        - User pastes huge changelog: +90K tokens
        - Total: 210K tokens (exceeds 200K limit)
        - Bug: If we used actual_prompt_tokens=120K, we'd think we're at 60%
        - Fix: Always re-estimate to see the 210K total

        The actual_prompt_tokens parameter is kept for API compatibility but ignored
        for compaction decisions. Use get_usage_stats() for display purposes where
        actual tokens are appropriate (staleness OK for showing recent stats).

        Args:
            messages: Current message history
            actual_prompt_tokens: IGNORED - kept for API compatibility only

        Returns:
            True if compaction is needed
        """
        # ALWAYS estimate current messages - never use stale actual_prompt_tokens
        # This ensures we detect large message additions that happen between API calls
        # Note: Dynamic date/time message adds ~30 tokens on each LLM call
        system_tokens = self.estimator.estimate_tokens(self.system_prompt)
        datetime_tokens = 30  # Approximate size of dynamic date/time message
        message_tokens = self.estimator.estimate_messages_tokens(messages)
        total_tokens = (
            system_tokens
            + datetime_tokens
            + self.tool_tokens
            + message_tokens
            + self.output_reserve
        )

        # Check threshold
        usage_ratio = total_tokens / self.context_limit
        return usage_ratio >= self.COMPACT_THRESHOLD

    def get_usage_stats(
        self, messages: List[Dict[str, Any]], actual_prompt_tokens: int = None
    ) -> Dict[str, Any]:
        """Get current context usage statistics.

        Args:
            messages: Current message history
            actual_prompt_tokens: Optional actual prompt tokens from latest API response (includes cache operations)

        Returns:
            Dict with usage statistics
        """
        # If we have actual prompt tokens from API (includes cache writes/reads), use those
        if actual_prompt_tokens is not None:
            # Actual prompt tokens already include tool schemas - don't add them again,
            # only split them out of the conversation count for display
            total_tokens = actual_prompt_tokens + self.output_reserve
            system_tokens = self.estimator.estimate_tokens(self.system_prompt)
            datetime_tokens = 30
            message_tokens = (
                actual_prompt_tokens - system_tokens - datetime_tokens - self.tool_tokens
            )

            return {
                "system_tokens": system_tokens + datetime_tokens,
                "tool_tokens": self.tool_tokens,
                "message_tokens": max(0, message_tokens),  # Ensure non-negative
                "output_reserve": self.output_reserve,
                "total_tokens": total_tokens,
                "context_limit": self.context_limit,
                "usage_ratio": total_tokens / self.context_limit,
                "usage_percent": int((total_tokens / self.context_limit) * 100),
            }

        # Fallback to estimation when actual tokens not available
        system_tokens = self.estimator.estimate_tokens(self.system_prompt)
        datetime_tokens = 30  # Approximate size of dynamic date/time message
        message_tokens = self.estimator.estimate_messages_tokens(messages)
        total_tokens = (
            system_tokens
            + datetime_tokens
            + self.tool_tokens
            + message_tokens
            + self.output_reserve
        )

        return {
            "system_tokens": system_tokens + datetime_tokens,  # Include datetime in system count
            "tool_tokens": self.tool_tokens,
            "message_tokens": message_tokens,
            "output_reserve": self.output_reserve,
            "total_tokens": total_tokens,
            "context_limit": self.context_limit,
            "usage_ratio": total_tokens / self.context_limit,
            "usage_percent": int((total_tokens / self.context_limit) * 100),
        }

    def _summarize_tool_output(self, tool_name: str, content: str) -> str:
        """Create an intelligent summary of a tool output.

        Different tools need different summarization strategies:
        - Navigation tools (get_repo_map): Just note they ran
        - read_file: Keep first/last lines with ellipsis
        - grep: Keep match count and first few results
        - run_shell: Command + exit code + key numbers

        Args:
            tool_name: Name of the tool that produced this output
            content: Original tool output content

        Returns:
            Summarized content string
        """
        content_str = str(content)
        original_len = len(content_str)

        # Tools that can be heavily summarized (low information loss)
        if tool_name == "get_repo_map":
            # Extract file count and some top-level info
            if "files analyzed" in content_str:
                import re

                match = re.search(r"(\d+)\s+files? analyzed", content_str)
                file_count = match.group(1) if match else "?"
            else:
                file_count = "?"
            # Extract first few class/function names
            lines = [
                line
                for line in content_str.split("\n")[:10]
                if "class" in line.lower() or "def" in line.lower()
            ]
            return f"[Pruned repo_map: {file_count} files analyzed, ~{original_len:,} chars of structure]"

        elif tool_name == "run_shell":
            # Extract command and summarize output
            lines = content_str.split("\n")
            command_line = lines[0] if lines else ""
            # Look for obvious success/failure indicators
            if "error" in content_str.lower() or "failed" in content_str.lower():
                status = "⚠ errors"
            else:
                status = "✓ success"
            # Extract any numbers (line counts, file counts, etc.)
            import re

            numbers = re.findall(r"\d+", content_str)
            num_summary = f", numbers: {', '.join(numbers[:5])}" if numbers else ""
            return f"[Pruned run_shell: {command_line[:60]}... → {status}{num_summary}]"

        elif tool_name == "grep":
            # Keep match count and first few matches
            lines = content_str.split("\n")
            match_lines = [line for line in lines if ":" in line and line.strip()]
            match_count = len(match_lines)
            first_matches = "\n".join(match_lines[:3])
            if match_count > 3:
                return f"[Pruned grep: {match_count} matches, first 3:\n{first_matches}\n... +{match_count - 3} more]"
            else:
                return f"[Pruned grep: {match_count} matches:\n{first_matches}]"

        # Tools that should preserve more content (high information value)
        elif tool_name == "read_file":
            # Keep first/last N lines with ellipsis
            lines = content_str.split("\n")
            # For very large content, always summarize even if few lines
            if len(content_str) > 10_000 and len(lines) <= 20:
                # Large file with few/no newlines - truncate to first/last chars
                if len(content_str) > 1000:
                    return f"{content_str[:500]}\n\n... [{len(content_str) - 1000} chars omitted] ...\n\n{content_str[-500:]}"
            if len(lines) <= 20:
                # Short files: keep everything
                return content_str
            else:
                # Long files: keep first 10 and last 10 lines
                first_10 = "\n".join(lines[:10])
                last_10 = "\n".join(lines[-10:])
                return f"{first_10}\n\n... [{len(lines) - 20} lines omitted] ...\n\n{last_10}"

        elif tool_name == "code_structure":
            # Keep first 500 chars (it's already compact)
            if len(content_str) <= 500:
                return content_str
            else:
                return content_str[:500] + f"\n\n... [+{len(content_str) - 500} chars omitted]"

        elif tool_name == "get_file_info":
            # Keep first 200 chars
            if len(content_str) <= 200:
                return content_str
            else:
                return content_str[:200] + f"... [+{len(content_str) - 200} chars]"

        # Default: generic truncation
        else:
            return f"[Tool output pruned - {tool_name} returned {original_len:,} chars]"

    def prune_tool_outputs(
        self, messages: List[Dict[str, Any]], intelligent: bool = False, force: bool = False
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Prune old tool outputs to reclaim token space.

        Walks backward through messages and prunes tool outputs beyond
        the PRUNE_PROTECT threshold (keeps last 40k tokens of tool outputs).

        Only prunes tool outputs older than the last 2 conversational turns
        (following OpenCode's approach to preserve recent context).

        Args:
            messages: Current message history
            intelligent: If True, use smart summarization; if False, simple deletion markers
            force: If True, bypass PRUNE_PROTECT and PRUNE_MINIMUM thresholds
                   (used for manual /prune command - prunes all eligible tool outputs)

        Returns:
            Tuple of (pruned_messages, tokens_saved)
        """
        # Calculate tokens to protect (recent tool outputs)
        recent_tokens = 0
        prune_candidates = []
        turns = 0

        # Walk backward through messages
        for i in range(len(messages) - 1, -1, -1):
            msg = messages[i]

            # Count user turns to skip the last 2 conversational turns
            if msg.get("role") == "user":
                turns += 1

            # Skip pruning for the most recent 2 user turns and their responses
            if turns < 2:
                continue

            # Only consider tool result messages
            if msg.get("role") != "tool":
                continue

            # Estimate tokens in tool output
            tokens = self.estimator.estimate_message_tokens(msg)

            # When forced (manual /prune), skip PRUNE_PROTECT and prune all eligible outputs
            if force or recent_tokens >= self.PRUNE_PROTECT:
                # Candidate for pruning
                prune_candidates.append((i, tokens, msg))
            else:
                # Still within protected range (only applies to automatic pruning)
                recent_tokens += tokens

        # Check if we can save enough tokens
        prunable_tokens = sum(t for _, t, _ in prune_candidates)
        if not force and prunable_tokens < self.PRUNE_MINIMUM:
            # Not worth pruning (unless forced)
            return messages, 0

        # Prune with intelligent summarization or simple markers
        pruned_messages = []
        tokens_saved = 0

        for i, msg in enumerate(messages):
            if any(idx == i for idx, _, _ in prune_candidates):
                pruned_msg = msg.copy()
                original_content = pruned_msg.get("content", "")
                original_tokens = self.estimator.estimate_message_tokens(msg)

                # Multimodal results (images, documents read with include_images): prune the
                # text only. str() of the block list would include the base64 image data.
                image_note = ""
                if isinstance(original_content, list):
                    image_count = sum(
                        1
                        for b in original_content
                        if isinstance(b, dict) and b.get("type") == "image_url"
                    )
                    original_content = "\n".join(
                        str(b.get("text") or "")
                        for b in original_content
                        if isinstance(b, dict) and b.get("type") == "text"
                    )
                    if image_count:
                        image_note = f"\n[{image_count} image(s) removed by pruning]"

                # Use intelligent summarization if requested, otherwise simple pruning
                if intelligent:
                    # Get tool name for intelligent summarization
                    tool_name = msg.get("name", "unknown")
                    summarized_content = self._summarize_tool_output(tool_name, original_content)
                else:
                    # Simple pruning: just replace with a marker
                    original_len = len(str(original_content))
                    summarized_content = f"[Tool output pruned - was {original_len:,} chars]"
                summarized_content += image_note

                # Update message with summarized content
                pruned_msg["content"] = summarized_content
                pruned_messages.append(pruned_msg)

                # Calculate tokens saved
                tokens_saved += original_tokens - self.estimator.estimate_message_tokens(pruned_msg)
            else:
                pruned_messages.append(msg)

        # Sanitize all assistant messages to remove tool calls with invalid names
        # Bedrock validates tool names against pattern: [a-zA-Z0-9_-]+
        # This prevents validation errors when sending pruned messages to the API
        # Also removes corresponding orphaned tool response messages to maintain valid conversation structure
        import re

        valid_pattern = re.compile(r"^[a-zA-Z0-9_-]+$")
        sanitized_messages = []
        invalid_tool_call_ids = set()  # Track IDs of removed tool calls

        # First pass: identify invalid tool calls and remove them
        for msg in pruned_messages:
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                tool_calls = msg["tool_calls"]

                # Filter out tool calls with invalid names
                valid_tool_calls = []
                for tc in tool_calls:
                    # Tool calls may be objects or dicts (newer LiteLLM converts them to
                    # dicts in place); dropping a call but keeping its result breaks Bedrock
                    if isinstance(tc, dict):
                        name = (tc.get("function") or {}).get("name") or ""
                        tc_id = tc.get("id")
                    else:
                        name = getattr(getattr(tc, "function", None), "name", None) or ""
                        tc_id = getattr(tc, "id", None)
                    if valid_pattern.match(name):
                        valid_tool_calls.append(tc)
                    else:
                        # Track this invalid tool call ID so we can remove its response
                        invalid_tool_call_ids.add(tc_id)

                # If we filtered out any invalid calls, create a cleaned message
                if len(valid_tool_calls) < len(tool_calls):
                    cleaned_msg = msg.copy()
                    cleaned_msg["tool_calls"] = valid_tool_calls if valid_tool_calls else None
                    sanitized_messages.append(cleaned_msg)
                else:
                    sanitized_messages.append(msg)
            else:
                sanitized_messages.append(msg)

        # Second pass: remove orphaned tool response messages
        if invalid_tool_call_ids:
            final_messages = []
            for msg in sanitized_messages:
                # Skip tool responses for invalid tool calls
                if msg.get("role") == "tool" and msg.get("tool_call_id") in invalid_tool_call_ids:
                    continue
                final_messages.append(msg)
            return final_messages, tokens_saved

        return sanitized_messages, tokens_saved

    def create_compaction(
        self, messages: List[Dict[str, Any]], completion_func: Callable
    ) -> Tuple[Dict[str, Any], str]:
        """Create a compaction summary using the LLM.

        Args:
            messages: Current message history
            completion_func: Function to call LLM (from agent)

        Returns:
            Tuple of (summary_message, summary_text)

        Raises:
            Exception: If LLM call fails
        """
        # Build compaction request
        compact_messages = messages + [{"role": "user", "content": self.COMPACTION_PROMPT}]

        # Call LLM to generate summary
        response = completion_func(compact_messages)
        summary_text = response.choices[0].message.content

        # Create summary message
        summary_message = {
            "role": "assistant",
            "content": f"[COMPACTION SUMMARY]\n\n{summary_text}",
            "metadata": {
                "is_compaction": True,
                "original_message_count": len(messages),
                "timestamp": datetime.now().isoformat(),
            },
        }

        return summary_message, summary_text

    def create_handoff(
        self,
        messages: List[Dict[str, Any]],
        completion_func: Callable,
        max_tokens: int,
    ) -> str:
        """Ask the LLM for a structured handoff note for continuing the work.

        Used by handoff compaction for small context windows: the conversation is
        replaced with the current request plus this note.

        Args:
            messages: Conversation to hand off (without the memory message)
            completion_func: Function to call the LLM, accepting (messages, max_tokens)
            max_tokens: Maximum tokens for the note

        Returns:
            Handoff note text

        Raises:
            Exception: If the LLM call fails or returns an empty note
        """
        prompt = self.HANDOFF_PROMPT.format(max_words=max(50, int(max_tokens * 0.6)))
        response = completion_func(messages + [{"role": "user", "content": prompt}], max_tokens)
        note = (response.choices[0].message.content or "").strip()
        if not note:
            raise ValueError("Empty handoff note")
        return note
