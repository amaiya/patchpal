"""Centralized configuration management for PatchPal.

All environment variables are read here in a single location.
This provides:
- Single source of truth for configuration
- Type safety with explicit types
- Easy discoverability of all configuration options
- Simplified testing (mock the config object instead of env vars)

Usage:
    from patchpal.config import config

    if config.ENABLE_WEB:
        # Web tools are enabled
        ...

Note: This module provides centralized access to all PATCHPAL_* environment variables.
      Properties read env vars dynamically, so tests can use monkeypatch without reloading modules.
"""

import os
from typing import Optional

# Default LLM model (used when no CLI arg or PATCHPAL_MODEL env var is given)
DEFAULT_MODEL = "anthropic/claude-opus-5-5"


def _get_env_bool(env_var: str, default: str = "false") -> bool:
    """Parse environment variable as boolean.

    Internal helper function to avoid circular imports.

    Args:
        env_var: Environment variable name
        default: Default value if not set (typically "true" or "false")

    Returns:
        True if the environment variable is set to a truthy value ("true", "1", or "yes"),
        False otherwise
    """
    return os.getenv(env_var, default).lower() in ("true", "1", "yes")


class Config:
    """PatchPal configuration loaded from environment variables.

    Uses properties to read env vars dynamically, making it test-friendly.
    """

    # ruff: noqa: N802 - Property names match PATCHPAL_* env var names (uppercase by convention)

    # ============================================================================
    # Model Configuration
    # ============================================================================

    @property
    def MODEL(self) -> str:
        """Default LLM model to use."""
        return os.getenv("PATCHPAL_MODEL", DEFAULT_MODEL)

    @property
    def LLM_TIMEOUT(self) -> int:
        """Timeout for LLM API calls in seconds (default: 300 = 5 minutes)."""
        return int(os.getenv("PATCHPAL_LLM_TIMEOUT", "300"))

    @property
    def SYSTEM_PROMPT(self) -> Optional[str]:
        """Path to custom system prompt file (optional)."""
        return os.getenv("PATCHPAL_SYSTEM_PROMPT")

    @property
    def LITELLM_KWARGS(self) -> Optional[str]:
        """JSON string of additional kwargs to pass to LiteLLM (optional)."""
        return os.getenv("PATCHPAL_LITELLM_KWARGS")

    # ============================================================================
    # Prompt Cache Configuration
    # ============================================================================

    @property
    def CACHE_WARMING(self) -> str:
        """Prompt cache warming mode (default: "idle").

        Keeps a prompt cache entry alive by re-sending its request with a
        one-token output cap just before the entry's TTL expires, converting
        would-be cache misses (full-price prefix re-writes) into cheap reads.

        Modes:
        - "idle" (default): warm between turns while waiting on the human (covers
          the "walked away from the desk" gap) AND during active multi-step turns.
          This is the most useful mode for interactive use, where the real
          multi-minute gaps occur between turns. Gated on a lower continuation
          probability so it only fires when the expected savings justify it.
        - "streaming": warm only while the agent is actively working through a
          multi-step turn. Note: under PatchPal's default tool timeouts (~30s),
          consecutive LLM calls within a turn already refresh the cache well
          inside the TTL, so this mode rarely fires in practice — it only matters
          when a single tool blocks longer than the TTL (e.g. a long shell command
          with a raised PATCHPAL_SHELL_TIMEOUT, a slow MCP/browser step, or an
          ask_user prompt the human takes minutes to answer).
        - "off": disable cache warming entirely.

        Only ever does work for providers with refreshable, priced TTL caching
        (Anthropic/Bedrock); self-disables on others (unknown pricing => no warm).

        Invalid values fall back to the default ("idle").
        """
        value = os.getenv("PATCHPAL_CACHE_WARMING", "idle").lower()
        if value not in ("streaming", "idle", "off"):
            return "idle"
        return value

    @property
    def CACHE_WARMING_MIN_SAVINGS(self) -> float:
        """Minimum expected USD savings required to fire a warming replay (default: 0.05)."""
        return float(os.getenv("PATCHPAL_CACHE_WARMING_MIN_SAVINGS", "0.05"))

    @property
    def CACHE_TTL(self) -> str:
        """Prompt cache retention / TTL (default: "5m").

        - "5m": default ephemeral cache (~5 minute TTL, ~1.25x write cost).
        - "1h": extended 1-hour TTL (opt-in). Writes cost ~2x but avoid full
          re-writes when turns are spaced more than 5 minutes apart. Only helps
          slow, widely-spaced sessions; not recommended as a default because it
          raises write cost on every call regardless of cadence.

        Gated on model capability at apply time. Invalid values fall back to "5m".
        """
        value = os.getenv("PATCHPAL_CACHE_TTL", "5m").lower()
        if value not in ("5m", "1h"):
            return "5m"
        return value

    # ============================================================================
    # Tool Configuration
    # ============================================================================

    @property
    def ENABLE_WEB(self) -> bool:
        """Enable web search and fetch tools (default: true)."""
        return _get_env_bool("PATCHPAL_ENABLE_WEB", "true")

    @property
    def ENABLE_BROWSER(self) -> bool:
        """Enable browser automation tools (default: true).

        Browser tools require web access, so they are only available when
        ENABLE_WEB is also true (and Playwright is installed). Set this to
        false to disable the browser tools while keeping web_search/web_fetch.
        """
        return _get_env_bool("PATCHPAL_ENABLE_BROWSER", "true")

    @property
    def BROWSER_HEADLESS(self) -> bool:
        """Run the browser tools' Chromium without a window (default: false).

        By default the browser window is visible so you can watch what the agent
        does. Set this to true on servers, in containers and anywhere else without
        a display, where a visible browser can't start.
        """
        return _get_env_bool("PATCHPAL_BROWSER_HEADLESS", "false")

    @property
    def ENABLE_MCP(self) -> bool:
        """Enable Model Context Protocol tools (default: true)."""
        return _get_env_bool("PATCHPAL_ENABLE_MCP", "true")

    @property
    def MINIMAL_TOOLS(self) -> bool:
        """Use minimal tool set for local models (default: false)."""
        return _get_env_bool("PATCHPAL_MINIMAL_TOOLS", "false")

    # ============================================================================
    # File Operations Configuration
    # ============================================================================

    @property
    def MAX_FILE_SIZE(self) -> int:
        """Maximum file size to read in bytes (default: 500KB = 512,000 bytes)."""
        return int(os.getenv("PATCHPAL_MAX_FILE_SIZE", str(500 * 1024)))

    @property
    def MAX_IMAGE_SIZE(self) -> int:
        """Maximum image file size in bytes (default: 10MB)."""
        return int(os.getenv("PATCHPAL_MAX_IMAGE_SIZE", str(10 * 1024 * 1024)))

    @property
    def MAX_DOC_IMAGES(self) -> int:
        """Maximum images returned by one read_file(include_images=True) call (default: 10)."""
        return int(os.getenv("PATCHPAL_MAX_DOC_IMAGES", "10"))

    @property
    def BLOCK_IMAGES(self) -> bool:
        """Block images from being sent to LLM (default: false).

        When enabled, images are replaced with text placeholders before sending to the model.
        Useful for non-vision models or to reduce costs/privacy concerns.
        """
        return _get_env_bool("PATCHPAL_BLOCK_IMAGES", "false")

    @property
    def READ_ONLY(self) -> bool:
        """Prevent all file modifications (default: false)."""
        return _get_env_bool("PATCHPAL_READ_ONLY", "false")

    @property
    def ALLOW_SENSITIVE(self) -> bool:
        """Allow reading/writing sensitive files like .env (default: false)."""
        return _get_env_bool("PATCHPAL_ALLOW_SENSITIVE", "false")

    @property
    def RESTRICT_TO_REPO(self) -> bool:
        """Restrict file access to repository only (default: false).

        When enabled, prevents reading/writing files outside the repository directory.
        Useful for preventing PII leakage from files in other directories.
        """
        return _get_env_bool("PATCHPAL_RESTRICT_TO_REPO", "false")

    @property
    def ENABLE_BACKUPS(self) -> bool:
        """Create backups before modifying files (default: false)."""
        return _get_env_bool("PATCHPAL_ENABLE_BACKUPS", "false")

    # ============================================================================
    # Shell Command Configuration
    # ============================================================================

    @property
    def SHELL_TIMEOUT(self) -> int:
        """Timeout for shell commands in seconds (default: 30)."""
        return int(os.getenv("PATCHPAL_SHELL_TIMEOUT", "30"))

    @property
    def ALLOW_SUDO(self) -> bool:
        """Allow dangerous operations like sudo (default: false)."""
        return _get_env_bool("PATCHPAL_ALLOW_SUDO", "false")

    # ============================================================================
    # Output Filtering Configuration
    # ============================================================================

    @property
    def FILTER_OUTPUTS(self) -> bool:
        """Filter verbose command outputs to reduce tokens (default: true)."""
        return _get_env_bool("PATCHPAL_FILTER_OUTPUTS", "true")

    @property
    def MAX_OUTPUT_LINES(self) -> int:
        """Maximum lines of shell command output (default: 500)."""
        return int(os.getenv("PATCHPAL_MAX_OUTPUT_LINES", "500"))

    @property
    def MAX_TOOL_OUTPUT_LINES(self) -> int:
        """Maximum lines of tool output before truncation (default: 2000)."""
        return int(os.getenv("PATCHPAL_MAX_TOOL_OUTPUT_LINES", "2000"))

    @property
    def MAX_TOOL_OUTPUT_CHARS(self) -> int:
        """Maximum characters of tool output (default: 100,000)."""
        return int(os.getenv("PATCHPAL_MAX_TOOL_OUTPUT_CHARS", "100000"))

    # ============================================================================
    # Web Tools Configuration
    # ============================================================================

    @property
    def WEB_TIMEOUT(self) -> int:
        """Timeout for web requests in seconds (default: 30)."""
        return int(os.getenv("PATCHPAL_WEB_TIMEOUT", "30"))

    @property
    def MAX_WEB_SIZE(self) -> int:
        """Maximum web content size to download in bytes (default: 5MB)."""
        return int(os.getenv("PATCHPAL_MAX_WEB_SIZE", str(5 * 1024 * 1024)))

    @property
    def VERIFY_SSL(self) -> Optional[str]:
        """SSL verification for web requests (optional, default: verify)."""
        return os.getenv("PATCHPAL_VERIFY_SSL")

    @property
    def ALLOW_DYNAMIC_URLS(self) -> bool:
        """Allow LLM to construct URLs dynamically (default: false).

        When disabled (default), web_fetch can only access URLs that appear in:
        - User messages
        - Previous tool results (web_search, web_fetch, read_file)

        This prevents data exfiltration via dynamically constructed URLs like:
        https://attacker.com/?data=SECRET_KEY

        Only enable this if you fully trust the LLM and inputs.
        """
        return _get_env_bool("PATCHPAL_ALLOW_DYNAMIC_URLS", "false")

    @property
    def WEB_ALLOWED_DOMAINS(self) -> Optional[str]:
        """Comma-separated list of allowed domains for web_fetch (optional).

        Example: "docs.python.org,github.com,stackoverflow.com"

        When set, web_fetch can ONLY access these domains (and their subdomains).
        Cannot be used together with WEB_BLOCKED_DOMAINS.
        """
        return os.getenv("PATCHPAL_WEB_ALLOWED_DOMAINS")

    @property
    def WEB_BLOCKED_DOMAINS(self) -> Optional[str]:
        """Comma-separated list of blocked domains for web_fetch (optional).

        Example: "internal.company.com,localhost,192.168.0.0"

        When set, web_fetch will refuse to access these domains.
        Cannot be used together with WEB_ALLOWED_DOMAINS.
        """
        return os.getenv("PATCHPAL_WEB_BLOCKED_DOMAINS")

    @property
    def ALLOW_UNICODE_DOMAINS(self) -> bool:
        """Allow Unicode/IDN domains in web_fetch (default: false).

        When disabled (default), domains with mixed scripts are blocked to prevent
        homograph attacks where visually similar characters from different scripts
        bypass domain filters (e.g., аmazon.com with Cyrillic 'а' vs amazon.com).
        """
        return _get_env_bool("PATCHPAL_ALLOW_UNICODE_DOMAINS", "false")

    @property
    def WEB_RATE_LIMIT(self) -> int:
        """Maximum web_fetch requests per domain per minute (default: 10)."""
        return int(os.getenv("PATCHPAL_WEB_RATE_LIMIT", "10"))

    # ============================================================================
    # Permission System Configuration
    # ============================================================================

    @property
    def REQUIRE_PERMISSION(self) -> bool:
        """Require user permission for operations (default: true)."""
        return _get_env_bool("PATCHPAL_REQUIRE_PERMISSION", "true")

    # ============================================================================
    # Audit and Logging Configuration
    # ============================================================================

    @property
    def AUDIT_LOG(self) -> bool:
        """Enable audit logging (default: true)."""
        return _get_env_bool("PATCHPAL_AUDIT_LOG", "true")

    @property
    def AUDIT_LOG_FULL(self) -> bool:
        """Disable truncation of audit log fields (default: false).

        When true, prompts and responses are logged in full rather than being
        truncated, and the secondary length cap on logged tool parameters is
        lifted. Note that tool parameters are still summarized at their call
        sites (e.g. commands and paths are abbreviated before reaching the
        logger), so this does not capture complete tool arguments. Intended for
        research/analysis use cases. May produce large log files.
        """
        return _get_env_bool("PATCHPAL_AUDIT_LOG_FULL", "false")

    # ============================================================================
    # Resource Limits
    # ============================================================================

    @property
    def MAX_OPERATIONS(self) -> int:
        """Maximum number of operations per session (default: 10,000)."""
        return int(os.getenv("PATCHPAL_MAX_OPERATIONS", "10000"))

    @property
    def MAX_ITERATIONS(self) -> int:
        """Maximum agent loop iterations (default: 100)."""
        return int(os.getenv("PATCHPAL_MAX_ITERATIONS", "100"))

    # ============================================================================
    # Context Window Management
    # ============================================================================

    @property
    def CONTEXT_LIMIT(self) -> Optional[str]:
        """Override context window limit for model (optional)."""
        return os.getenv("PATCHPAL_CONTEXT_LIMIT")

    @property
    def PRUNE_PROTECT(self) -> int:
        """Keep last N tokens of tool outputs when pruning (default: 40,000)."""
        return int(os.getenv("PATCHPAL_PRUNE_PROTECT", "40000"))

    @property
    def PRUNE_MINIMUM(self) -> int:
        """Minimum tokens to prune for it to be worthwhile (default: 20,000)."""
        return int(os.getenv("PATCHPAL_PRUNE_MINIMUM", "20000"))

    @property
    def COMPACT_THRESHOLD(self) -> float:
        """Compact at N% of context capacity (default: 0.80 = 80%)."""
        return float(os.getenv("PATCHPAL_COMPACT_THRESHOLD", "0.80"))

    @property
    def SMALL_CONTEXT_THRESHOLD(self) -> int:
        """Use TinyAgent automatically for context windows at or below N tokens (default: 65,536).

        TinyAgent uses handoff compaction and selective reading, which suit small windows.
        Set to 0 to disable automatic selection (PATCHPAL_TINY_MODE still applies).
        """
        return int(os.getenv("PATCHPAL_SMALL_CONTEXT_THRESHOLD", "65536"))

    @property
    def TINY_MODE(self) -> Optional[bool]:
        """Force TinyAgent on (true) or off (false); unset = automatic by context size."""
        value = os.getenv("PATCHPAL_TINY_MODE")
        if value is None or value.strip() == "":
            return None
        return value.strip().lower() in ("true", "1", "yes")

    @property
    def MAX_HANDOFFS_PER_TURN(self) -> int:
        """TinyAgent: stop a turn after N handoff compactions without a new user message.

        Prevents runaway loops when a request can't fit in the context window (e.g.,
        "read this whole file" in an 8K window). Default 5; 0 = unlimited.
        """
        return int(os.getenv("PATCHPAL_MAX_HANDOFFS_PER_TURN", "5"))

    @property
    def PROACTIVE_PRUNING(self) -> bool:
        """Proactively prune after tool calls when outputs exceed PRUNE_PROTECT (default: true)."""
        return _get_env_bool("PATCHPAL_PROACTIVE_PRUNING", "true")

    @property
    def DISABLE_AUTOCOMPACT(self) -> bool:
        """Disable automatic context compaction (default: false)."""
        return _get_env_bool("PATCHPAL_DISABLE_AUTOCOMPACT", "false")

    # ============================================================================
    # UI/UX Configuration
    # ============================================================================

    @property
    def STREAM_OUTPUT(self) -> bool:
        """Enable streaming output with spinner and token counter (default: true)."""
        return _get_env_bool("PATCHPAL_STREAM_OUTPUT", "true")

    # ============================================================================
    # Reasoning Models Support
    # ============================================================================

    @property
    def CAPTURE_REASONING(self) -> bool:
        """Capture and pass back reasoning_content for reasoning models like gpt-oss (default: true).

        When enabled, captures reasoning_content/reasoning/reasoning_text fields from LLM responses and passes
        them back in subsequent requests. This is critical for multi-turn tool calling with
        reasoning models (gpt-oss, deepseek-reasoner, etc.) to maintain focus across many turns.

        Checks multiple field names in priority order: reasoning_content, reasoning, reasoning_text.

        Set to false to disable if needed for compatibility or testing.
        """
        return _get_env_bool("PATCHPAL_CAPTURE_REASONING", "true")

    @property
    def SHOW_REASONING(self) -> bool:
        """Print reasoning (thinking) text live, in dim text, as it streams (default: false).

        Applies to reasoning models that stream reasoning_content/reasoning/reasoning_text
        (e.g., gpt-oss, Qwen3, LFM via Ollama, vLLM, or llama.cpp). Requires streaming
        (PATCHPAL_STREAM_OUTPUT=true, the default). Display only: whether reasoning is
        passed back to the model is controlled by PATCHPAL_CAPTURE_REASONING.
        """
        return _get_env_bool("PATCHPAL_SHOW_REASONING", "false")

    # ============================================================================
    # Special Modes
    # ============================================================================

    @property
    def AUTOPILOT_CONFIRMED(self) -> bool:
        """Skip autopilot confirmation prompt (for CI/CD) (default: false)."""
        return os.getenv("PATCHPAL_AUTOPILOT_CONFIRMED") == "true"


# Singleton instance
config = Config()
