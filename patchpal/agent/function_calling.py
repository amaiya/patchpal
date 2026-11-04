"""Custom agent implementation using LiteLLM directly."""

import inspect
import json
import logging
import os
import platform
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

import litellm
from rich.console import Console
from rich.markdown import Markdown

from patchpal.agent.usage import UsageCallback, report_usage
from patchpal.cli.streaming import stream_completion
from patchpal.config import DEFAULT_MODEL, config
from patchpal.context import ContextManager
from patchpal.tools.definitions import get_tools

# Suppress verbose LiteLLM logging
litellm.suppress_debug_info = True
logging.getLogger("LiteLLM").setLevel(logging.WARNING)
logging.getLogger("litellm").setLevel(logging.WARNING)

# LLM API timeout in seconds (default: 300 seconds = 5 minutes)
# Can be overridden with PATCHPAL_LLM_TIMEOUT environment variable
LLM_TIMEOUT = config.LLM_TIMEOUT


def _is_bedrock_arn(model_id: str) -> bool:
    """Check if a model ID is a Bedrock ARN.

    Supports all Bedrock inference profile ARN formats:
    - arn:aws:bedrock:region:account:inference-profile/profile-id
    - arn:aws-us-gov:bedrock:region:account:inference-profile/profile-id
    - arn:aws:bedrock:region:account:application-inference-profile/app-id
    - arn:aws-us-gov:bedrock:region:account:application-inference-profile/app-id
    """
    return (
        model_id.startswith("arn:aws")
        and ":bedrock:" in model_id
        and "inference-profile/" in model_id
    )


def _is_application_inference_profile(model_id: str) -> bool:
    """Check if a model ID is a Bedrock application inference profile (tagged profile).

    Application inference profiles are tagged profiles that don't include the underlying
    model name in the ARN, making it impossible to statically determine model capabilities.

    Args:
        model_id: Model identifier (may or may not have bedrock/ prefix)

    Returns:
        True if this is an application inference profile ARN
    """
    return ":application-inference-profile/" in model_id


def _normalize_bedrock_model_id(model_id: str) -> str:
    """Normalize Bedrock model ID to ensure it has the bedrock/ prefix.

    Args:
        model_id: Model identifier, may or may not have bedrock/ prefix

    Returns:
        Model ID with bedrock/ prefix if it's a Bedrock model
    """
    # If it already has bedrock/ prefix, return as-is
    if model_id.startswith("bedrock/"):
        return model_id

    # If it looks like a Bedrock ARN, add the prefix
    if _is_bedrock_arn(model_id):
        # Application inference profiles require the converse API
        if ":application-inference-profile/" in model_id:
            return f"bedrock/converse/{model_id}"
        else:
            return f"bedrock/{model_id}"

    # If it's a standard Bedrock model ID (e.g., anthropic.claude-v2)
    # Check if it looks like a Bedrock model format
    if "." in model_id and any(
        provider in model_id for provider in ["anthropic", "amazon", "meta", "cohere", "ai21"]
    ):
        return f"bedrock/{model_id}"

    return model_id


def _setup_bedrock_env():
    """Set up Bedrock-specific environment variables for LiteLLM.

    Configures custom region and endpoint URL for AWS Bedrock (including GovCloud and VPC endpoints).
    Maps AWS SDK standard variables and PatchPal-specific variables to LiteLLM's expected format.

    Region precedence:
    1. AWS_BEDROCK_REGION (PatchPal-specific)
    2. AWS_REGION (AWS SDK standard)
    3. AWS_DEFAULT_REGION (AWS SDK standard)
    4. AWS_REGION_NAME (LiteLLM-specific)

    Endpoint precedence:
    1. AWS_BEDROCK_ENDPOINT (PatchPal-specific)
    2. AWS_ENDPOINT_URL_BEDROCK_RUNTIME (AWS SDK standard, boto3 1.28.0+)
    3. AWS_ENDPOINT_URL (AWS SDK global, boto3 1.28.0+)
    4. AWS_BEDROCK_RUNTIME_ENDPOINT (LiteLLM-specific)
    """
    # Set custom region (e.g., us-gov-east-1 for GovCloud)
    bedrock_region = (
        os.getenv("AWS_BEDROCK_REGION")
        or os.getenv("AWS_REGION")
        or os.getenv("AWS_DEFAULT_REGION")
        or os.getenv("AWS_REGION_NAME")
    )

    if bedrock_region:
        # Set AWS_REGION_NAME for LiteLLM (takes precedence)
        if not os.getenv("AWS_REGION_NAME"):
            os.environ["AWS_REGION_NAME"] = bedrock_region
        # Also set AWS_REGION for boto3 compatibility
        if not os.getenv("AWS_REGION"):
            os.environ["AWS_REGION"] = bedrock_region

    # Set custom endpoint URL (e.g., VPC endpoint or GovCloud endpoint)
    # Check for custom endpoint in order of precedence:
    # 1. AWS_BEDROCK_ENDPOINT (PatchPal-specific)
    # 2. AWS_ENDPOINT_URL_BEDROCK_RUNTIME (AWS SDK standard, boto3 1.28.0+)
    # 3. AWS_ENDPOINT_URL (AWS SDK global endpoint, boto3 1.28.0+)
    # 4. AWS_BEDROCK_RUNTIME_ENDPOINT (LiteLLM-specific)
    bedrock_endpoint = (
        os.getenv("AWS_BEDROCK_ENDPOINT")
        or os.getenv("AWS_ENDPOINT_URL_BEDROCK_RUNTIME")
        or os.getenv("AWS_ENDPOINT_URL")
        or os.getenv("AWS_BEDROCK_RUNTIME_ENDPOINT")
    )
    if bedrock_endpoint and not os.getenv("AWS_BEDROCK_RUNTIME_ENDPOINT"):
        os.environ["AWS_BEDROCK_RUNTIME_ENDPOINT"] = bedrock_endpoint


def _is_govcloud_bedrock(model_id: str) -> bool:
    """Check if the model is using AWS GovCloud Bedrock.

    Args:
        model_id: Model identifier

    Returns:
        True if using GovCloud Bedrock
    """
    # Check if model ID contains us-gov region
    if "us-gov" in model_id.lower():
        return True

    # Check if AWS_BEDROCK_REGION environment variable indicates GovCloud
    bedrock_region = os.getenv("AWS_BEDROCK_REGION", "")
    if bedrock_region.startswith("us-gov"):
        return True

    # Check AWS_REGION_NAME as fallback (set by _setup_bedrock_env)
    region_name = os.getenv("AWS_REGION_NAME", "")
    if region_name.startswith("us-gov"):
        return True

    return False


# Get tool definitions (with web tools optionally disabled for air-gapped environments)
WEB_TOOLS_ENABLED = config.ENABLE_WEB
TOOLS, TOOL_FUNCTIONS = get_tools(web_tools_enabled=WEB_TOOLS_ENABLED)


# Detect platform and generate platform-specific guidance
os_name = platform.system()  # 'Linux', 'Darwin', 'Windows'

if os_name == "Windows":
    PLATFORM_INFO = """## Platform: Windows
Commands execute in Windows shell (CMD-compatible commands work in both CMD and PowerShell):
- Use: `dir`, `type`, `copy`, `move`, `del`, `mkdir`, `rmdir`
- Search: `findstr` (grep), `dir /s` (find), `where` (which)
- Path format: Use backslashes `C:\\path\\to\\file.txt`
  - For relative paths: Use `.\\Documents` NOT `./Documents`
  - For current directory: Use `.` or omit the path prefix
- Chain commands: `&&` or `&`
- Variables: `%VARIABLE%`
- PowerShell: For PowerShell-specific commands, use `powershell -Command "Your-Command"` or `pwsh -Command "Your-Command"`
"""
else:  # Linux or macOS
    PLATFORM_INFO = f"""## Platform: {os_name} (Unix-like)
"""

# Build web tools description
WEB_USAGE_DESC = ""
if WEB_TOOLS_ENABLED:
    WEB_USAGE_DESC = """
- Use web_search when you encounter unfamiliar errors, need documentation, or want to research solutions
- Use web_fetch to read documentation pages, download examples, or fetch office documents"""


def _get_current_datetime_message() -> str:
    """Generate current date system message.

    Called dynamically on each LLM API call to ensure the date is always current.

    Date granularity ONLY (no minute-resolution time): the date is appended to the
    end of the system message, which is part of the cached prefix. Any change to it
    invalidates the prompt cache on Bedrock/Anthropic, so a minute-resolution clock
    would break caching on every minute rollover. A date-only string changes at
    most once per day, so the system message stays byte-identical across a session
    and the cache is not perturbed. Minute-level precision is not needed for the
    agent's purposes.

    Returns:
        Formatted date string for injection into system messages
    """
    now = datetime.now()
    current_date = now.strftime("%A, %B %d, %Y")  # e.g., "Wednesday, January 15, 2026"

    return f"## Current Date\nToday is {current_date}."


# Rough characters of extracted text per document page, used to size the suggested range
_CHARS_PER_DOC_PAGE = 3000


def _document_truncation_hint(
    tool_name: str, tool_args: Dict[str, Any], max_chars: int
) -> Optional[str]:
    """Hint for a truncated read_file of a PDF/PPTX/DOCX, or None for other results.

    The generic hints suggest read_lines, which refuses binary documents.
    """
    path = tool_args.get("path") if isinstance(tool_args, dict) else None
    if tool_name != "read_file" or not isinstance(path, str):
        return None
    ext = os.path.splitext(path)[1].lower()
    if ext in (".pdf", ".pptx", ".ppt"):
        unit = "pages" if ext == ".pdf" else "slides"
        per_call = max(1, max_chars // _CHARS_PER_DOC_PAGE)
        example = "1" if per_call == 1 else f"1-{per_call}"
        return (
            f"[Document text truncated to ~{max_chars:,} characters. read_lines can't read "
            f"this file. To read more, call read_file(path={path!r}, pages='{example}') and "
            f"continue with the next range of {unit}. Read only the {unit} you need.]"
        )
    if ext in (".docx", ".doc"):
        return (
            f"[Document text truncated to ~{max_chars:,} characters. DOCX files can't be read "
            f"in parts with read_file or read_lines. If you need the rest, use run_shell to "
            f"save the document's text to a .txt file, then read that with read_lines.]"
        )
    return None


def _load_system_prompt() -> str:
    """Load system prompt from markdown file and substitute dynamic values.

    Checks PATCHPAL_SYSTEM_PROMPT environment variable for custom prompt path.

    Note: Date/time is NOT included here - it's dynamically injected on each API call
    via _get_current_datetime_message() to prevent staleness in long sessions.

    Returns:
        The formatted system prompt string
    """
    # Check for custom system prompt path from environment variable
    custom_prompt_path = config.SYSTEM_PROMPT

    if custom_prompt_path:
        # Use custom prompt file
        prompt_path = os.path.expanduser(custom_prompt_path)
        if not os.path.isfile(prompt_path):
            print(
                f"\033[1;33m⚠️  Warning: Custom system prompt file not found: {prompt_path}\033[0m"
            )
            print("\033[1;33m   Falling back to default system prompt.\033[0m\n")
            # Fall back to default
            prompt_path = os.path.join(
                os.path.dirname(__file__), "..", "prompts", "system_prompt.md"
            )
    else:
        # Use default prompt from package directory
        prompt_path = os.path.join(os.path.dirname(__file__), "..", "prompts", "system_prompt.md")

    # Read the prompt template
    with open(prompt_path, "r", encoding="utf-8") as f:
        prompt_template = f.read()

    # Prepare template variables
    template_vars = {
        "platform_info": PLATFORM_INFO,
        "web_usage": WEB_USAGE_DESC,
    }

    # Substitute variables - gracefully handle missing variables
    # This allows custom prompts to omit variables they don't need
    try:
        return prompt_template.format(**template_vars)
    except KeyError as e:
        # Missing variable in template - warn but continue with partial substitution
        print(f"\033[1;33m⚠️  Warning: System prompt references undefined variable: {e}\033[0m")
        print(f"\033[1;33m   Available variables: {', '.join(template_vars.keys())}\033[0m")
        print("\033[1;33m   Attempting partial substitution...\033[0m\n")

        # Try to substitute what we can by replacing unmatched placeholders with empty strings
        result = prompt_template
        for key, value in template_vars.items():
            result = result.replace(f"{{{key}}}", str(value))
        return result
    except Exception as e:
        print(f"\033[1;33m⚠️  Warning: Error processing system prompt template: {e}\033[0m")
        print("\033[1;33m   Using prompt as-is without variable substitution.\033[0m\n")
        return prompt_template


# Load the system prompt at module initialization
SYSTEM_PROMPT = _load_system_prompt()


def _supports_prompt_caching(model_id: str) -> bool:
    """Check if the model supports prompt caching.

    Args:
        model_id: LiteLLM model identifier

    Returns:
        True if the model supports prompt caching
    """
    # Anthropic models support caching (direct API or via Bedrock)
    if "anthropic" in model_id.lower() or "claude" in model_id.lower():
        return True
    # Bedrock Nova models support caching
    if model_id.startswith("bedrock/") and "amazon.nova" in model_id.lower():
        return True
    # Bedrock ARNs (all types): enable caching and let Bedrock handle it
    # If the underlying model doesn't support caching, Bedrock will ignore the markers
    if model_id.startswith("bedrock/") and "inference-profile/" in model_id:
        return True
    return False


def _invalid_arguments_message(tool_name: str) -> str:
    """Return the tool result for a call whose arguments aren't valid JSON.

    Small models often try to read several files with one read_file call (e.g., after
    listing files with find), producing malformed arguments. Saying how to fix it, rather
    than just that the JSON was invalid, stops them from retrying the same way.

    Args:
        tool_name: Name of the tool that was called

    Returns:
        Error message for the model
    """
    message = f"Error: Invalid JSON arguments for {tool_name}."
    if tool_name in ("read_file", "read_lines"):
        return (
            f"{message} {tool_name} reads one file per call; to read several files, make a "
            f"separate {tool_name} call for each (or use run_shell with grep/head)."
        )
    return f"{message} Arguments must be a single JSON object, with one tool call per action."


def _repair_tool_arguments(arguments: Any) -> str:
    """Return a valid JSON object string for tool call arguments that failed to parse.

    Small models sometimes emit malformed arguments, e.g. a valid object followed by extra
    text or a second object ('{"path": "a.md"}{"path": "b.md"}'). Keeps the first JSON object
    if there is one, so the history still records what was attempted; otherwise returns "{}".

    Args:
        arguments: The raw arguments string from the model

    Returns:
        A string that json.loads() parses to a dict
    """
    if isinstance(arguments, str):
        try:
            value, _ = json.JSONDecoder().raw_decode(arguments.lstrip())
            if isinstance(value, dict):
                return json.dumps(value)
        except (json.JSONDecodeError, ValueError):
            pass
    return "{}"


def _tool_call_text(tool_call: Any) -> str:
    """Render a stored tool call (LiteLLM object or dict) as one line of text."""
    fn = getattr(tool_call, "function", None)
    if fn is None and isinstance(tool_call, dict):
        fn = tool_call.get("function") or {}
    if isinstance(fn, dict):
        name, args = fn.get("name"), fn.get("arguments")
    else:
        name, args = getattr(fn, "name", None), getattr(fn, "arguments", None)
    return f"[Tool call] {name or 'unknown_tool'}({args or ''})"


def _content_to_text(content: Any) -> str:
    """Return message content as text; non-text blocks (e.g., images) become a placeholder."""
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            else:
                parts.append("[non-text content omitted]")
        return "\n".join(p for p in parts if p)
    return "" if content is None else str(content)


def _tool_blocks_to_text(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rewrite tool calls and tool results as plain text for a request sent without tools.

    Compaction calls don't send ``tools=``, and providers treat tool blocks without it
    differently (LiteLLM rewrites them to text with a warning for Bedrock, adds a dummy
    tool for Anthropic, and passes them through unchanged for OpenAI-compatible servers,
    whose chat templates vary). Converting here gives every provider the same input.

    - Assistant messages with tool calls become text-only assistant messages: their
      text plus one "[Tool call] name(arguments)" line per call.
    - Tool results become user messages: "[Tool result: name]" plus the result text.
      Non-text blocks such as images are replaced with a placeholder.
    - A converted tool result is merged into an adjacent user message, so user and
      assistant roles keep alternating (some local chat templates require this).

    Converted messages keep only role and content, like LiteLLM's Bedrock rewrite.
    Other messages are passed through unchanged. The input is never modified.

    Args:
        messages: Messages for the request (without the system prompt)

    Returns:
        New message list with no tool blocks
    """
    result: List[Dict[str, Any]] = []
    prev_converted = False  # Whether result[-1] is a user message made from a tool result

    for msg in messages:
        role = msg.get("role")

        if role == "assistant" and msg.get("tool_calls"):
            lines = [_content_to_text(msg.get("content")).strip()]
            lines += [_tool_call_text(tc) for tc in msg["tool_calls"]]
            result.append({"role": "assistant", "content": "\n".join(x for x in lines if x)})
            prev_converted = False
            continue

        converted = role == "tool"
        if converted:
            label = f"[Tool result: {msg.get('name') or 'tool'}]"
            text = _content_to_text(msg.get("content"))
            msg = {"role": "user", "content": f"{label}\n{text}" if text else label}

        prev = result[-1] if result else None
        if (
            prev is not None
            and role in ("tool", "user")
            and prev.get("role") == "user"
            and (converted or prev_converted)
            and isinstance(prev.get("content"), str)
            and isinstance(msg.get("content"), str)
        ):
            result[-1] = {"role": "user", "content": f"{prev['content']}\n\n{msg['content']}"}
            prev_converted = True
            continue

        result.append(msg)
        prev_converted = converted

    return result


def _apply_prompt_caching(messages: List[Dict[str, Any]], model_id: str) -> List[Dict[str, Any]]:
    """Apply prompt caching markers to messages following OpenCode's strategy.

    Caches:
    - The FIRST system message only (the system prompt, with the date-only
      line appended at its end). Any later system message is NOT cached.
    - Last 2 non-system messages (recent context, any role except system)

    IMPORTANT: AWS Bedrock enforces a hard limit of 4 cache control blocks per request.
    Markers are added to copies of messages, never to the caller's message dicts, so
    they do not persist into self.messages across iterations. Existing markers are
    still counted so we never exceed the 4 marker limit.

    Args:
        messages: List of message dictionaries
        model_id: LiteLLM model identifier

    Returns:
        Modified messages with cache markers
    """
    if not _supports_prompt_caching(model_id):
        return messages

    # Determine cache marker format based on provider
    # Anthropic models (direct or via Bedrock) use cache_control
    # Nova models use cachePoint
    # For Bedrock ARNs without model name, default to cache_control (most common)
    if model_id.startswith("bedrock/") and "amazon.nova" in model_id.lower():
        # Nova models explicitly use cachePoint (no configurable TTL field)
        cache_marker = {"cachePoint": {"type": "default"}}
    else:
        # Anthropic models (direct or via Bedrock) use cache_control
        # Also default for Bedrock ARNs (most use Anthropic/Claude)
        ephemeral: Dict[str, Any] = {"type": "ephemeral"}
        # Opt-in extended 1-hour TTL (PATCHPAL_CACHE_TTL=1h). The `ttl` field is
        # part of Anthropic's NATIVE API spec only. Bedrock uses a different
        # prompt-caching format and rejects/ignores a `ttl` inside cache_control
        # (see BerriAI/litellm#17250), silently falling back to the default 5m
        # TTL. So only emit `ttl` for the Anthropic-direct path; on Bedrock it
        # would be a no-op at best and a 400 at worst.
        is_anthropic_direct = model_id.startswith("anthropic/") and not model_id.startswith(
            "bedrock/"
        )
        if config.CACHE_TTL == "1h" and is_anthropic_direct:
            ephemeral["ttl"] = "1h"
        cache_marker = {"cache_control": ephemeral}

    # Count existing cache markers across all messages
    def count_cache_markers(msgs):
        count = 0
        for msg in msgs:
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and (
                        "cache_control" in block or "cachePoint" in block
                    ):
                        count += 1
        return count

    existing_cache_count = count_cache_markers(messages)

    # AWS Bedrock has a hard limit of 4 cache control blocks
    max_cache_markers = 4
    available_slots = max_cache_markers - existing_cache_count

    # Debug logging
    import os

    if os.environ.get("PATCHPAL_DEBUG_CACHE") == "true":
        print("\n[CACHE DEBUG] _apply_prompt_caching called")
        print(f"  Total messages: {len(messages)}")
        print(f"  Existing cache markers: {existing_cache_count}")
        print(f"  Available slots: {available_slots}")
        # Show which messages have markers
        marked_indices = []
        for i, msg in enumerate(messages):
            if isinstance(msg.get("content"), list):
                for block in msg["content"]:
                    if isinstance(block, dict) and (
                        "cache_control" in block or "cachePoint" in block
                    ):
                        marked_indices.append(i)
                        break
        print(f"  Messages with existing markers: {marked_indices}")

    if available_slots <= 0:
        # Already at or over limit, don't add any more cache markers
        if os.environ.get("PATCHPAL_DEBUG_CACHE") == "true":
            print("  Result: No slots available, returning without changes")
        return messages

    # Find system messages (usually at the start)
    system_messages = [i for i, msg in enumerate(messages) if msg.get("role") == "system"]

    # Only the FIRST system message (system prompt + date-only line) is a stable
    # cache prefix. Any later system message must NOT be cached: a breakpoint
    # there is wasted (Bedrock allows only 4) and volatile content can
    # invalidate the prefix. Restrict caching to the first system message only.
    system_messages = system_messages[:1]

    # Find last 2 non-system messages (recent context)
    non_system_messages = [i for i, msg in enumerate(messages) if msg.get("role") != "system"]
    last_two_indices = (
        non_system_messages[-2:] if len(non_system_messages) >= 2 else non_system_messages
    )

    if os.environ.get("PATCHPAL_DEBUG_CACHE") == "true":
        print(f"  Last 2 non-system indices: {last_two_indices}")

    # Build list of candidate indices to cache (prioritize system messages)
    candidates = []

    # Add the (single) system message first. `system_messages` was already
    # restricted to the first system message above; any later system message
    # is deliberately excluded.
    for idx in system_messages:
        msg = messages[idx]
        # Check if this message already has any cache markers
        has_cache = False
        if isinstance(msg.get("content"), list):
            has_cache = any(
                "cache_control" in block or "cachePoint" in block
                for block in msg["content"]
                if isinstance(block, dict)
            )
        if not has_cache:
            candidates.append(idx)

    # Add last 2 messages (if not already in candidates)
    for idx in last_two_indices:
        if idx not in candidates:  # Avoid duplicates if system message is also in last 2
            msg = messages[idx]
            # Check if this message already has any cache markers
            has_cache = False
            if isinstance(msg.get("content"), list):
                has_cache = any(
                    "cache_control" in block or "cachePoint" in block
                    for block in msg["content"]
                    if isinstance(block, dict)
                )
            if not has_cache:
                candidates.append(idx)

    import os

    if os.environ.get("PATCHPAL_DEBUG_CACHE") == "true":
        print(f"  Candidates for marking: {candidates}")
        print(f"  Will mark first {available_slots} candidates")

    # Apply cache markers to candidates, respecting the available slots
    # This ensures we never exceed the 4 marker limit
    for idx in candidates[:available_slots]:
        msg = messages[idx]

        if isinstance(msg.get("content"), list):
            # Already structured - add cache marker to a COPY of the last content
            # block. Mutating in place would persist the marker into self.messages,
            # where stale markers accumulate and use up Bedrock's 4 slots.
            if msg["content"] and isinstance(msg["content"][-1], dict):
                messages[idx] = {
                    **msg,
                    "content": msg["content"][:-1] + [{**msg["content"][-1], **cache_marker}],
                }
        else:
            # Convert simple string content to structured format with cache marker
            content_text = msg.get("content", "")
            if content_text:  # Only convert non-empty content
                messages[idx] = {
                    **msg,
                    "content": [{"type": "text", "text": content_text, **cache_marker}],
                }

    if os.environ.get("PATCHPAL_DEBUG_CACHE") == "true":
        # Show final state
        final_marked = []
        for i, msg in enumerate(messages):
            if isinstance(msg.get("content"), list):
                for block in msg["content"]:
                    if isinstance(block, dict) and (
                        "cache_control" in block or "cachePoint" in block
                    ):
                        final_marked.append(i)
                        break
        print(f"  Final messages with markers: {final_marked}")
        print(f"  Markers applied to indices: {[c for c in candidates[:available_slots]]}")

    return messages


class PatchPalAgent:
    """Simple agent that uses LiteLLM for tool calling."""

    agent_type = "function_calling"

    def __init__(
        self,
        model_id: str = DEFAULT_MODEL,
        custom_tools: Optional[List[Callable]] = None,
        enabled_tools: Optional[List[str]] = None,
        litellm_kwargs: Optional[Dict[str, Any]] = None,
        on_usage: Optional[UsageCallback] = None,
    ):
        """Initialize the agent.

        Args:
            model_id: LiteLLM model identifier
            custom_tools: Optional list of Python functions to add as tools
            enabled_tools: Optional list of tool names to enable (whitelist). If provided,
                          only these tools will be available. Takes precedence over
                          PATCHPAL_ENABLED_TOOLS environment variable.
            litellm_kwargs: Optional dict of extra parameters to pass to litellm.completion()
                          (e.g., {"reasoning_effort": "high"} for reasoning models)
            on_usage: Optional callback called once per LLM call with a usage dict
                     (see create_agent for the fields). Errors in it are printed, not raised.
        """
        # Per-call usage hook (None = disabled)
        self.on_usage = on_usage

        # Store custom tools
        self.custom_tools = custom_tools or []
        self.custom_tool_funcs = {func.__name__: func for func in self.custom_tools}

        # Configure enabled tools (parameter takes precedence over environment variable)
        if enabled_tools is not None:
            self.enabled_tools = enabled_tools
        else:
            env_enabled = os.getenv("PATCHPAL_ENABLED_TOOLS")
            if env_enabled:
                self.enabled_tools = [t.strip() for t in env_enabled.split(",")]
            else:
                self.enabled_tools = None  # No filtering - all tools available

        # Convert ollama/ to ollama_chat/ for LiteLLM compatibility
        if model_id.startswith("ollama/"):
            model_id = model_id.replace("ollama/", "ollama_chat/", 1)

        self.model_id = _normalize_bedrock_model_id(model_id)

        # Initialize image handler for vision model support
        from patchpal.tools.image_handler import ImageHandler

        self.image_handler = ImageHandler(self.model_id)

        # Register Ollama models as supporting native function calling
        # LiteLLM defaults to JSON mode if not explicitly registered
        if self.model_id.startswith("ollama_chat/"):
            # Suppress verbose output from register_model
            import sys
            from io import StringIO

            old_stdout = sys.stdout
            sys.stdout = StringIO()
            try:
                litellm.register_model(
                    {"model_cost": {self.model_id: {"supports_function_calling": True}}}
                )
            finally:
                sys.stdout = old_stdout

        # Set up Bedrock environment if needed
        if self.model_id.startswith("bedrock/"):
            _setup_bedrock_env()

        # Conversation history (list of message dicts)
        self.messages: List[Dict[str, Any]] = []

        # Initialize context manager
        self.system_prompt = self._build_system_prompt()
        self.context_manager = ContextManager(self.model_id, self.system_prompt)
        # Count tool schemas toward context usage from the start (before the first call)
        self.context_manager.set_tools(self._build_tools())

        # Check if auto-compaction is enabled (default: True)
        self.enable_auto_compact = not config.DISABLE_AUTOCOMPACT

        # Track last compaction to prevent compaction loops
        self._last_compaction_message_count = 0

        # Track cumulative token usage across all LLM calls
        self.total_llm_calls = 0
        self.cumulative_input_tokens = 0
        self.cumulative_output_tokens = 0

        # Track last prompt tokens from most recent API response (includes cache operations)
        # This is the ACTUAL token count sent to the API, used for accurate context management
        self.last_prompt_tokens = None

        # Track cache-related tokens (for Anthropic/Bedrock models with prompt caching)
        self.cumulative_cache_creation_tokens = 0
        self.cumulative_cache_read_tokens = 0

        # Track OpenAI cache tokens (prompt_tokens_details.cached_tokens)
        self.cumulative_openai_cached_tokens = 0

        # Track cumulative costs across all LLM calls
        self.cumulative_cost = 0.0
        self.last_message_cost = 0.0

        # LiteLLM settings for models that need parameter dropping
        self.litellm_kwargs = {}
        if self.model_id.startswith("bedrock/"):
            self.litellm_kwargs["drop_params"] = True
            # Configure LiteLLM to handle Bedrock's strict message alternation requirement
            # This must be set globally, not as a completion parameter
            litellm.modify_params = True
        elif self.model_id.startswith("openai/") and os.getenv("OPENAI_API_BASE"):
            # Custom OpenAI-compatible servers (vLLM, etc.) often don't support all parameters
            self.litellm_kwargs["drop_params"] = True

        # Merge in any user-provided litellm_kwargs
        if litellm_kwargs:
            self.litellm_kwargs.update(litellm_kwargs)

        # Detect capabilities for application inference profiles
        # These ARNs don't include model names, so we test with a minimal request
        self.prompt_caching_supported = None  # None = untested, True/False after test
        self.detected_model_name = None  # Store detected model for cost tracking
        if _is_application_inference_profile(self.model_id):
            # Test capabilities with a minimal request
            try:
                from patchpal.agent.bedrock_profile_utils import detect_model_capabilities

                print("\033[2mℹ️  Detecting model capabilities...\033[0m", flush=True)
                self.prompt_caching_supported, self.detected_model_name = detect_model_capabilities(
                    self.model_id, self.litellm_kwargs
                )
                if self.prompt_caching_supported:
                    print("\033[2m✓ Prompt caching is supported\033[0m", flush=True)
                else:
                    print("\033[2m✗ Prompt caching is not supported\033[0m", flush=True)

                if self.detected_model_name:
                    print(f"\033[2m✓ Detected model: {self.detected_model_name}\033[0m", flush=True)

                    # Pass the detected model to LiteLLM on every call (see with_base_model)
                    from patchpal.agent.bedrock_profile_utils import with_base_model

                    self.litellm_kwargs = with_base_model(
                        self.litellm_kwargs, self.detected_model_name
                    )

                    # Update context limit based on detected model
                    try:
                        model_info = litellm.get_model_info(f"bedrock/{self.detected_model_name}")
                        max_input = model_info.get("max_input_tokens")
                        if max_input and isinstance(max_input, (int, float)) and max_input > 0:
                            self.context_manager.set_context_limit(int(max_input))
                    except Exception:
                        pass  # Keep default limit
                else:
                    print(
                        "\033[2m⚠  Could not detect underlying model name (cost tracking may be inaccurate)\033[0m",
                        flush=True,
                    )
            except Exception:
                # If test fails, assume caching not supported and model unknown
                self.prompt_caching_supported = False
                self.detected_model_name = None
        elif _supports_prompt_caching(self.model_id):
            self.prompt_caching_supported = True
        else:
            self.prompt_caching_supported = False

        # Determine the EFFECTIVE cache TTL the provider will actually honor.
        # The 1h option only takes effect on the Anthropic-native API path; on
        # Bedrock the `ttl` field is ignored/rejected (see _apply_prompt_caching
        # and BerriAI/litellm#17250), so the real TTL there stays 5 minutes.
        is_anthropic_direct = self.model_id.startswith(
            "anthropic/"
        ) and not self.model_id.startswith("bedrock/")
        if config.CACHE_TTL == "1h" and not is_anthropic_direct:
            print(
                "\033[2m⚠  PATCHPAL_CACHE_TTL=1h is only honored on the Anthropic-native API; "
                "this model uses Bedrock, which ignores it. Falling back to the 5-minute TTL. "
                "Use PATCHPAL_CACHE_WARMING=idle to keep the cache alive between turns instead.\033[0m",
                flush=True,
            )
        effective_ttl_1h = config.CACHE_TTL == "1h" and is_anthropic_direct

        # Initialize prompt-cache warmer (keeps the cached prefix alive across
        # long tool-running turns and idle gaps). Only constructed when the model
        # actually supports refreshable TTL caching; otherwise it would never do
        # work. The warmer is further self-gating on pricing, so it is a no-op on
        # providers without priced cache rates (OpenAI/local models).
        self.cache_warmer = None
        if self.prompt_caching_supported and config.CACHE_WARMING != "off":
            try:
                from patchpal.agent.cache_warmer import CacheWarmer

                # Fire at ~90% of the TTL the provider will ACTUALLY honor, not
                # the requested one — otherwise a 1h schedule on a 5m Bedrock
                # cache would warm far too late and every post-5m turn would miss.
                ttl_seconds = 3600 if effective_ttl_1h else 300
                # Invoke with the exact model id the real calls use (the ARN for
                # inference profiles) so the replay hits a valid endpoint and the
                # same cache entry. Use the resolved model name only for pricing,
                # since Bedrock ARNs aren't in LiteLLM's cost map.
                pricing_model_id = (
                    f"bedrock/{self.detected_model_name}"
                    if self.detected_model_name
                    else self.model_id
                )
                self.cache_warmer = CacheWarmer(
                    model_id=self.model_id,
                    mode=config.CACHE_WARMING,
                    ttl_seconds=ttl_seconds,
                    min_savings=config.CACHE_WARMING_MIN_SAVINGS,
                    litellm_kwargs=self.litellm_kwargs,
                    pricing_model_id=pricing_model_id,
                )
            except Exception:
                # Warming is a best-effort optimization; never fail init over it.
                self.cache_warmer = None

        # Load MEMORY.md if it exists and has non-template content
        self._load_project_memory()

        # Log session start
        try:
            from patchpal.tools.audit import log_session_start

            log_session_start(agent_type=self.agent_type, model=self.model_id)
        except Exception:
            pass  # Don't fail if audit logging fails

    def _load_project_memory(self):
        """Load MEMORY.md file at session start if it has non-template content."""
        try:
            from patchpal.tools.common import get_memory_info

            info = get_memory_info()

            # Build the message - include full content if user added info, otherwise just
            # location (a missing file is treated like the empty template; it's created on
            # first write)
            if info["has_content"]:
                name = info.get("name", "MEMORY.md")
                memory_msg = f"""# Project Memory (from {name})

{info["content"]}

The information above is from {name} ({info["location_note"]}) and persists across sessions.
To update it, use edit_file("{info["path"]}", ...) or write_file("{info["path"]}", ...)."""
            else:
                # Empty template - just inform agent
                memory_msg = f"""# Project Memory (MEMORY.md)

Your project memory file is located at: {info["path"]}

It's currently empty (just the template). The file is automatically loaded at session start.

Note: You can use MEMORY.md in either location:
- Repository root: MEMORY.md (can be version controlled)
- Home directory: ~/.patchpal/repos/<repo-name>/MEMORY.md (default)
Repository root takes priority if both exist."""

            # Add as a system message at the start
            self.messages.insert(
                0,
                {
                    "role": "system",
                    "content": memory_msg,
                    "metadata": {"is_memory": True},
                },
            )
        except Exception:
            # If loading fails, silently continue (don't break agent initialization)
            pass

    def _prune_tool_outputs_inline(self, max_chars: int, truncation_message: str) -> int:
        """Unified pruning function for tool outputs.

        Args:
            max_chars: Maximum characters to keep per tool output
            truncation_message: Message to append after truncation

        Returns:
            Number of characters pruned
        """
        pruned_chars = 0
        for msg in self.messages:
            if msg.get("role") == "tool" and msg.get("content"):
                content = msg["content"]

                # Multimodal content containing images: keep the images (they bypass normal
                # truncation limits for vision analysis) but truncate large text blocks, such
                # as the text of a document read with include_images
                if self.image_handler.should_skip_pruning(content):
                    new_blocks = []
                    for block in content:
                        is_text = isinstance(block, dict) and block.get("type") == "text"
                        text = block.get("text") if is_text else None
                        if text and len(text) > max_chars:
                            pruned_chars += len(text) - max_chars
                            block = {**block, "text": text[:max_chars] + truncation_message}
                        new_blocks.append(block)
                    msg["content"] = new_blocks
                    continue

                content_size = len(str(content))
                if content_size > max_chars:
                    original_size = content_size
                    msg["content"] = str(content)[:max_chars] + truncation_message
                    pruned_chars += original_size - len(msg["content"])
        return pruned_chars

    def _is_openai_model(self) -> bool:
        """Check if the current model is an OpenAI model.

        Used for model-specific behavior (e.g., cache token tracking, image handling).

        Returns:
            True if the model is OpenAI, False otherwise
        """
        model_lower = self.model_id.lower()
        return (
            "openai" in model_lower or "gpt" in model_lower or self.model_id.startswith("openai/")
        )

    def _build_tools(self) -> List[Dict[str, Any]]:
        """Build the tool schema list sent with each request (built-in + custom).

        Returns:
            List of tool schemas
        """
        # Import from definitions to get ALL tools (including optional ones)
        from patchpal.tools.definitions import TOOLS as ALL_TOOLS

        if self.enabled_tools is not None:
            # Filter tools if enabled_tools is specified
            tools = [t for t in ALL_TOOLS if t["function"]["name"] in self.enabled_tools]
        else:
            # Use the default filtered list (excludes optional tools)
            tools = list(TOOLS)

        if self.custom_tools:
            from patchpal.tools.tool_schema import function_to_tool_schema

            for func in self.custom_tools:
                tools.append(function_to_tool_schema(func))

        return tools

    def _build_system_prompt(self) -> str:
        """Return the system prompt for this agent (subclasses may extend it)."""
        return SYSTEM_PROMPT

    def _tool_output_limits(self):
        """Return (max_lines, max_chars) for a single tool result (subclasses may tighten)."""
        return config.MAX_TOOL_OUTPUT_LINES, config.MAX_TOOL_OUTPUT_CHARS

    def _should_stop_turn(self) -> Optional[str]:
        """Return a message to end the current turn early, or None to continue.

        Checked after each in-turn compaction. PatchPalAgent never stops early;
        subclasses (e.g., TinyAgent) can use this to stop runaway compaction loops.
        """
        return None

    def _truncation_hint(
        self,
        tool_name: str,
        tool_args: Dict[str, Any],
        truncated_output: str,
        max_lines: int,
        max_chars: int,
    ) -> str:
        """Return the hint appended to a truncated tool result (subclasses may customize)."""
        doc_hint = _document_truncation_hint(tool_name, tool_args, max_chars)
        if doc_hint:
            return doc_hint
        return (
            f"Output exceeded limits ({max_lines:,} lines or {max_chars:,} characters).\n"
            f"Consider:\n"
            f"- Using read_lines() to read files in chunks\n"
            f"- Using shell commands to filter output (e.g., grep, head, tail)\n"
            f"- Refining the command to produce less output"
        )

    def _call_compaction_llm(self, msgs: List[Dict[str, Any]], max_tokens: int):
        """Call the LLM for compaction (summary or handoff note) and track usage.

        Args:
            msgs: Conversation messages (system prompt is prepended here)
            max_tokens: Maximum output tokens

        Returns:
            LiteLLM response
        """
        # Prepare messages with system prompt. No tools are sent, so tool calls and
        # results are converted to plain text (see _tool_blocks_to_text)
        messages = [{"role": "system", "content": self.system_prompt}] + _tool_blocks_to_text(msgs)
        # Apply prompt caching for supported models
        messages = _apply_prompt_caching(messages, self.model_id)

        response = litellm.completion(
            model=self.model_id,
            messages=messages,
            max_tokens=max_tokens,
            timeout=LLM_TIMEOUT,
            **self.litellm_kwargs,
        )

        # Track token usage and cost from compaction call
        self._record_usage(response, kind="compaction")

        return response

    def _record_usage(self, response, kind: str) -> Optional[int]:
        """Count one LLM call's tokens and cost, and report it to on_usage if set.

        Args:
            response: LiteLLM response
            kind: "turn" for main-loop calls, "compaction" for compaction calls

        Returns:
            The call's prompt_tokens for main-loop calls (used for reactive context
            management), or None if unavailable or for compaction calls
        """
        self.total_llm_calls += 1
        last_prompt_tokens = None
        if hasattr(response, "usage") and response.usage:
            if hasattr(response.usage, "prompt_tokens"):
                # LiteLLM already includes cache operations in prompt_tokens for Anthropic/Bedrock
                # (see litellm/llms/anthropic/chat/transformation.py)
                if kind == "turn":
                    last_prompt_tokens = response.usage.prompt_tokens
                    self.last_prompt_tokens = last_prompt_tokens  # Store for /status command
                self.cumulative_input_tokens += response.usage.prompt_tokens
            if hasattr(response.usage, "completion_tokens"):
                self.cumulative_output_tokens += response.usage.completion_tokens
            # Track cache statistics (Anthropic/Bedrock prompt caching)
            if (
                hasattr(response.usage, "cache_creation_input_tokens")
                and response.usage.cache_creation_input_tokens
            ):
                self.cumulative_cache_creation_tokens += response.usage.cache_creation_input_tokens
            if (
                hasattr(response.usage, "cache_read_input_tokens")
                and response.usage.cache_read_input_tokens
            ):
                self.cumulative_cache_read_tokens += response.usage.cache_read_input_tokens

            # Per-call cache instrumentation (main loop only): logs this call's
            # write/read split so cache behavior can be confirmed with data.
            # Zero overhead unless PATCHPAL_DEBUG_CACHE=true.
            if kind == "turn" and os.environ.get("PATCHPAL_DEBUG_CACHE") == "true":
                _call_writes = getattr(response.usage, "cache_creation_input_tokens", 0) or 0
                _call_reads = getattr(response.usage, "cache_read_input_tokens", 0) or 0
                _call_prompt = getattr(response.usage, "prompt_tokens", 0) or 0
                _denom = _call_writes + _call_reads
                _hit = (_call_reads / _denom * 100) if _denom else 0.0
                print(
                    f"[CACHE DEBUG] call #{self.total_llm_calls}: "
                    f"prompt={_call_prompt} write={_call_writes} "
                    f"read={_call_reads} this-call-hit={_hit:.1f}%"
                )

            # Track OpenAI cache tokens (prompt_tokens_details.cached_tokens)
            # Only track for OpenAI models to avoid LiteLLM cross-contamination
            if self._is_openai_model() and hasattr(response.usage, "prompt_tokens_details"):
                prompt_details = response.usage.prompt_tokens_details
                if hasattr(prompt_details, "cached_tokens") and prompt_details.cached_tokens:
                    self.cumulative_openai_cached_tokens += prompt_details.cached_tokens

        # Track cost from this LLM call
        cost = self._calculate_cost(response)

        report_usage(
            getattr(self, "on_usage", None),
            response,
            kind=kind,
            call_index=self.total_llm_calls,
            model=self.model_id,
            cost=cost,
            openai_model=self._is_openai_model(),
        )

        return last_prompt_tokens

    def _perform_auto_compaction(self):
        """Perform automatic context window compaction.

        This method is called when the context window reaches COMPACT_THRESHOLD
        (default: 80% capacity). It attempts pruning first, then full compaction if needed.
        """
        # Don't compact if we have very few messages - compaction summary
        # could be longer than the messages being removed
        # Instead, use aggressive pruning since high capacity with few messages
        # indicates large tool outputs rather than conversation depth
        if len(self.messages) < 10:
            print(
                f"\033[2m   Only {len(self.messages)} messages - using aggressive pruning instead of summarization\033[0m"
            )

            # Aggressively truncate all large tool outputs (5K chars)
            pruned_chars = self._prune_tool_outputs_inline(
                max_chars=5_000,
                truncation_message="\n\n[... content truncated during compaction. Use read_lines or grep for targeted access ...]",
            )

            stats_after = self.context_manager.get_usage_stats(self.messages)
            if pruned_chars > 0:
                print(
                    f"\033[1;32m✓ Context reduced to {stats_after['usage_percent']}% through aggressive pruning (removed ~{pruned_chars:,} chars)\033[0m\n"
                )
            else:
                print(
                    f"\033[1;33m⚠️  No large tool outputs to prune. Context at {stats_after['usage_percent']}%.\033[0m"
                )
                print("\033[1;33m   Consider using '/clear' to start fresh.\033[0m\n")

            # Update tracker to prevent immediate re-compaction
            self._last_compaction_message_count = len(self.messages)
            return

        # Prevent compaction loops - don't compact again if we just did
        # and haven't added significant new messages
        messages_since_last_compact = len(self.messages) - self._last_compaction_message_count
        if self._last_compaction_message_count > 0 and messages_since_last_compact < 3:
            # Just compacted recently and haven't added enough new context
            print(
                f"\033[2m   Skipping compaction - only {messages_since_last_compact} messages since last compact\033[0m"
            )
            return

        stats_before = self.context_manager.get_usage_stats(self.messages)

        print(
            f"\n\033[1;33m⚠️  Context window at {stats_before['usage_percent']}% capacity. Compacting...\033[0m"
        )
        print(
            f"\033[2m   Current: {stats_before['total_tokens']:,} / {stats_before['context_limit']:,} tokens "
            f"(system: {stats_before['system_tokens']:,}, tools: {stats_before.get('tool_tokens', 0):,}, "
            f"messages: {stats_before['message_tokens']:,}, "
            f"output reserve: {stats_before['output_reserve']:,})\033[0m"
        )
        print(
            f"\033[2m   Messages: {len(self.messages)} total, last compaction at message {self._last_compaction_message_count}\033[0m"
        )

        # Phase 1: Try pruning old tool outputs first (simple pruning, no summarization)
        pruned_messages, tokens_saved = self.context_manager.prune_tool_outputs(
            self.messages, intelligent=False
        )

        if tokens_saved > 0:
            self.messages = pruned_messages
            print(
                f"\033[2m   Pruned old tool outputs (saved ~{tokens_saved:,} tokens)\033[0m",
                flush=True,
            )

            # Check if pruning was enough
            if not self.context_manager.needs_compaction(self.messages):
                stats_after = self.context_manager.get_usage_stats(self.messages)
                print(
                    f"\033[1;32m✓ Context reduced to {stats_after['usage_percent']}% through pruning "
                    f"({stats_after['total_tokens']:,} tokens)\033[0m\n"
                )
                return

        # Phase 2: Full compaction needed
        # EMERGENCY: If context is at or over capacity (≥100%), do aggressive pruning first
        # Otherwise the summarization request itself will exceed context limits
        stats_after_prune = self.context_manager.get_usage_stats(self.messages)
        if stats_after_prune["usage_ratio"] >= 1.0:
            print(
                f"\033[1;31m   ⚠️  Context at or over capacity ({stats_after_prune['usage_percent']}%)!\033[0m"
            )
            print(
                "\033[2m   Emergency: Aggressively pruning recent large tool outputs...\033[0m",
                flush=True,
            )

            # Truncate large tool outputs (10K chars - less aggressive than 5K for few-messages case)
            emergency_pruned = self._prune_tool_outputs_inline(
                max_chars=10_000,
                truncation_message="\n\n[... content truncated due to context window limits ...]",
            )

            if emergency_pruned > 0:
                print(
                    f"\033[2m   Emergency pruned ~{emergency_pruned:,} chars from large tool outputs\033[0m",
                    flush=True,
                )
                stats_after_emergency = self.context_manager.get_usage_stats(self.messages)
                print(
                    f"\033[2m   Context now at {stats_after_emergency['usage_percent']}% capacity\033[0m",
                    flush=True,
                )

                # If still over 150%, give up and recommend /clear
                if stats_after_emergency["usage_ratio"] > 1.5:
                    print(
                        f"\033[1;31m✗ Context still too large for compaction ({stats_after_emergency['usage_percent']}%)\033[0m"
                    )
                    print("\033[1;33m   Please use '/clear' to start a fresh session.\033[0m\n")
                    return

        print("\033[2m   Generating conversation summary...\033[0m", flush=True)

        try:
            # Create compaction using the LLM
            def compaction_completion(msgs):
                return self._call_compaction_llm(msgs, self.context_manager.output_reserve)

            # Keep project memory (MEMORY.md) out of compaction: it's loaded once at session
            # start and never restored, so summarizing it would lose its content
            memory_messages = [m for m in self.messages if m.get("metadata", {}).get("is_memory")]
            conversation = [m for m in self.messages if not m.get("metadata", {}).get("is_memory")]

            summary_msg, summary_text = self.context_manager.create_compaction(
                conversation,
                compaction_completion,
            )

            # Replace message history with compacted version
            # Strategy: Keep memory + summary + recent complete turns (preserve tool call/result pairs)
            # This ensures Bedrock's strict message structure requirements are met

            # Find complete assistant turns (assistant message + all its tool results)
            # Walk backwards and keep complete turns
            preserved_messages = []
            i = len(conversation) - 1
            turns_kept = 0
            max_turns_to_keep = 2  # Keep last 2 complete turns

            while i >= 0 and turns_kept < max_turns_to_keep:
                msg = conversation[i]

                if msg.get("role") == "user":
                    # Found start of a turn, keep it and everything after
                    preserved_messages = conversation[i:]
                    turns_kept += 1
                    i -= 1
                elif msg.get("role") == "assistant":
                    # Keep going back to find all tool results for this assistant message
                    i -= 1
                elif msg.get("role") == "tool":
                    # Part of current turn, keep going back
                    i -= 1
                else:
                    i -= 1

            if preserved_messages:
                self.messages = memory_messages + [summary_msg] + preserved_messages
            else:
                # Fallback: keep all messages plus summary
                self.messages = memory_messages + [summary_msg] + conversation

            # Show results
            stats_after = self.context_manager.get_usage_stats(self.messages)
            print(
                f"\033[1;32m✓ Compaction complete. Saved {stats_before['total_tokens'] - stats_after['total_tokens']:,} tokens ({stats_before['usage_percent']}% → {stats_after['usage_percent']}%)\033[0m\n"
            )

            # Update last compaction tracker
            self._last_compaction_message_count = len(self.messages)

        except Exception as e:
            # Compaction failed - warn but continue
            print(f"\033[1;31m✗ Compaction failed: {e}\033[0m\n", flush=True)
            print(
                "\033[1;33m   Continuing without compaction. Consider starting a new session.\033[0m\n"
            )

    def _compute_cost_from_tokens(self, usage):
        """Manually calculate cost from token usage using model pricing.

        Args:
            usage: The usage object from the LLM response

        Returns:
            float: The calculated cost in dollars
        """
        try:
            # For application inference profiles, use detected model name for pricing
            model_for_pricing = self.model_id
            if _is_application_inference_profile(self.model_id) and self.detected_model_name:
                # Map detected model name to a pricing model
                # e.g., "anthropic.claude-3-5-sonnet-20241022-v2:0" -> "bedrock/anthropic.claude-3-5-sonnet-20241022-v2:0"
                if not self.detected_model_name.startswith("bedrock/"):
                    model_for_pricing = f"bedrock/{self.detected_model_name}"
                else:
                    model_for_pricing = self.detected_model_name

            model_info = litellm.get_model_info(model_for_pricing)
            input_cost_per_token = model_info.get("input_cost_per_token", 0)
            output_cost_per_token = model_info.get("output_cost_per_token", 0)

            # Get cached input cost (OpenAI models have cache_read_input_token_cost in LiteLLM)
            cached_input_cost_per_token = model_info.get("cached_input_cost_per_token", 0)
            if not cached_input_cost_per_token:
                # Try LiteLLM's actual field name for OpenAI cached tokens
                cached_input_cost_per_token = model_info.get("cache_read_input_token_cost", 0)

            # Apply GovCloud pricing adjustment (20% higher than commercial regions)
            # GovCloud Bedrock pricing is approximately 1.2x commercial pricing
            if self.model_id.startswith("bedrock/") and _is_govcloud_bedrock(self.model_id):
                govcloud_multiplier = 1.2
                input_cost_per_token *= govcloud_multiplier
                output_cost_per_token *= govcloud_multiplier
                cached_input_cost_per_token *= govcloud_multiplier

            cost = 0.0

            # Handle Anthropic/Bedrock cache pricing
            # Cache writes cost 1.25x, cache reads cost 0.1x of base price
            cache_creation_tokens = 0
            cache_read_tokens = 0

            if hasattr(usage, "cache_creation_input_tokens") and usage.cache_creation_input_tokens:
                cache_creation_tokens = usage.cache_creation_input_tokens
                cost += cache_creation_tokens * input_cost_per_token * 1.25

            if hasattr(usage, "cache_read_input_tokens") and usage.cache_read_input_tokens:
                cache_read_tokens = usage.cache_read_input_tokens
                cost += cache_read_tokens * input_cost_per_token * 0.1

            # Handle OpenAI cache pricing (prompt_tokens_details.cached_tokens)
            # IMPORTANT: For Bedrock, LiteLLM populates prompt_tokens_details.cached_tokens
            # with cache_read_input_tokens for compatibility, but we already handled those above.
            # Only process this field if we're NOT using Bedrock-style cache fields.
            openai_cached_tokens = 0
            if not (cache_creation_tokens or cache_read_tokens):  # Only for non-Bedrock models
                if (
                    hasattr(usage, "prompt_tokens_details")
                    and usage.prompt_tokens_details is not None
                ):
                    prompt_details = usage.prompt_tokens_details
                    if hasattr(prompt_details, "cached_tokens") and prompt_details.cached_tokens:
                        # Ensure cached_tokens is a number, not a mock or None
                        if isinstance(prompt_details.cached_tokens, (int, float)):
                            openai_cached_tokens = prompt_details.cached_tokens
                            # Use cached_input_cost_per_token if available, otherwise fallback to 0.5x multiplier
                            if cached_input_cost_per_token > 0:
                                cost += openai_cached_tokens * cached_input_cost_per_token
                            else:
                                # Fallback: OpenAI cached tokens typically cost 50% of regular input
                                cost += openai_cached_tokens * input_cost_per_token * 0.5

            # Regular input tokens (excluding all cache tokens)
            regular_input = (
                usage.prompt_tokens
                - cache_creation_tokens
                - cache_read_tokens
                - openai_cached_tokens
            )
            cost += regular_input * input_cost_per_token

            # Output tokens
            cost += usage.completion_tokens * output_cost_per_token

            return cost
        except Exception:
            # If pricing data is unavailable, return 0
            return 0.0

    def _calculate_cost(self, response):
        """Calculate cost from LLM response and update cumulative tracking.

        Args:
            response: The LLM response object

        Returns:
            float: The calculated cost in dollars
        """
        try:
            # Try litellm's built-in cost calculator first
            cost = litellm.completion_cost(completion_response=response)
        except Exception:
            cost = 0.0

        if not cost and hasattr(response, "usage") and response.usage:
            # Fallback: manual calculation using model pricing
            cost = self._compute_cost_from_tokens(response.usage)

        if isinstance(cost, (int, float)) and cost > 0:
            self.cumulative_cost += cost
            self.last_message_cost = cost

        return cost

    def run(
        self,
        user_message: str,
        max_iterations: int = 100,
        output_type: Any = None,
        max_output_retries: Optional[int] = None,
        *,
        audit_prompt: Optional[str] = None,
    ) -> Any:
        """Run the agent on a user message.

        Args:
            user_message: The user's request
            max_iterations: Maximum number of agent iterations (default: 100)
            output_type: Optional Pydantic model (or any type supported by
                ``pydantic.TypeAdapter``). If given, the final answer is parsed as JSON,
                validated, and returned as an instance of this type.
            max_output_retries: Retries after a validation failure when ``output_type``
                is set (default: 2). Each retry sends the validation error to the model.
            audit_prompt: What to record as the prompt in the audit log, if not
                ``user_message`` (e.g. the "/skill args" the user typed)

        Returns:
            The agent's final response (str), or a validated ``output_type`` instance

        Raises:
            OutputValidationError: If ``output_type`` is set and the final answer still
                doesn't validate after all retries
        """
        from patchpal.tools.audit import audited_run

        return audited_run(
            lambda: self._run(user_message, max_iterations, output_type, max_output_retries),
            user_message,
            audit_prompt,
        )

    def _run(
        self,
        user_message: str,
        max_iterations: int,
        output_type: Any,
        max_output_retries: Optional[int],
    ) -> Any:
        if output_type is None:
            return self._run_turn(user_message, max_iterations)

        from patchpal.agent.structured import run_structured

        return run_structured(
            lambda msg, is_retry: self._run_turn(msg, max_iterations, track_urls=not is_retry),
            user_message,
            output_type,
            max_output_retries,
        )

    def _run_turn(
        self, user_message: str, max_iterations: int = 100, track_urls: bool = True
    ) -> str:
        """Run one agent turn and return the final text response.

        ``track_urls=False`` is for messages PatchPal generates from model output (e.g.,
        structured-output retries): their URLs must not count as user-provided.
        """
        if track_urls and not config.ALLOW_DYNAMIC_URLS:
            from patchpal.tools.web_tools import get_url_tracker

            get_url_tracker().add_urls_from_text(user_message)

        # A real turn supersedes any pending idle-warming replay: cancel it so a
        # background warm can't collide with the live request we're about to make.
        if self.cache_warmer is not None:
            self.cache_warmer.cancel()

        # Add user message to history
        self.messages.append({"role": "user", "content": user_message})

        # Check for compaction BEFORE starting work
        # This ensures we never compact mid-execution and lose tool results
        # Always estimates current messages to avoid staleness issues (no actual_prompt_tokens)
        if self.enable_auto_compact and self.context_manager.needs_compaction(self.messages):
            self._perform_auto_compaction()

        # Agent loop with interrupt handling
        try:
            result = self._run_agent_loop(max_iterations)
            # Turn finished: arm idle warming so the cached prefix stays alive
            # while we wait on the human (only honored in "idle" mode; a no-op in
            # "streaming" mode and when economically not worthwhile).
            if self.cache_warmer is not None:
                self.cache_warmer.arm(warming_streaming=False)
            return result
        except KeyboardInterrupt:
            # Clean up conversation state if interrupted mid-execution
            self._cleanup_interrupted_state()
            raise  # Re-raise so CLI can handle it

    def _cleanup_interrupted_state(self):
        """Clean up conversation state after KeyboardInterrupt.

        If the last message is an assistant message with tool_calls but no
        corresponding tool responses, we need to either remove the message
        or add error responses to maintain valid conversation structure.

        Also clears any pending images for OpenAI that weren't injected.
        """
        # Clear any pending images that weren't injected
        self.image_handler.clear_pending_images()

        # Cancel any pending warming replay; the interrupted conversation state
        # no longer matches the recorded snapshot.
        if self.cache_warmer is not None:
            self.cache_warmer.cancel()

        if not self.messages:
            return

        # Find the most recent assistant message. The interrupt may come after some
        # tool results in the batch were already added (e.g., Ctrl-C during the 2nd
        # of 3 tool calls), so the last message is not necessarily the assistant's.
        idx = len(self.messages) - 1
        while idx >= 0 and self.messages[idx].get("role") == "tool":
            idx -= 1
        if idx < 0:
            return

        last_msg = self.messages[idx]

        # Check if it is an assistant message with tool_calls
        if last_msg.get("role") == "assistant" and last_msg.get("tool_calls"):
            tool_calls = last_msg["tool_calls"]

            # Collect tool responses already added after this assistant message
            response_ids = {
                msg.get("tool_call_id")
                for msg in self.messages[idx + 1 :]
                if msg.get("role") == "tool"
            }

            # Add error responses for any tool calls still missing a result.
            # Bedrock/Anthropic reject every later request if any are missing.
            for tool_call in tool_calls:
                if tool_call.id not in response_ids:
                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "name": tool_call.function.name,
                            "content": "Error: Operation interrupted by user (Ctrl-C)",
                        }
                    )

    def _run_agent_loop(self, max_iterations: int) -> str:
        """Internal method that runs the agent loop.

        Separated from run() to enable proper interrupt handling.

        Args:
            max_iterations: Maximum number of agent iterations

        Returns:
            The agent's final response
        """
        # Agent loop
        # Track consecutive empty responses (no content + no tool calls).
        # Common with some local models (e.g., GPT-OSS-120B on vLLM) due to
        # intermittent harmony-format parsing hiccups. A bounded retry usually
        # recovers since the failure is probabilistic.
        empty_response_retries = 0
        empty_response_max_retries = int(os.environ.get("PATCHPAL_EMPTY_RETRY_MAX", "2"))
        for iteration in range(max_iterations):
            # A new real LLM call is about to be made: cancel any pending warming
            # replay so it can't fire against a stale snapshot or collide with the
            # live call we're about to issue.
            if self.cache_warmer is not None:
                self.cache_warmer.cancel()

            # For OpenAI: inject images collected from the previous iteration's tool
            # results as a user message. OpenAI doesn't support images in tool results,
            # so they are held as pending and must be added here - after the tool
            # results and before the next LLM call - so the model actually sees them.
            if self.image_handler.has_pending_images():
                self.image_handler.inject_pending_images(self.messages)

            # Show thinking message
            print("\033[2m🤔 Thinking...\033[0m", flush=True)

            # Prepare messages with system prompt and dynamic date.
            # The date is regenerated on each call (prevents staleness in long
            # sessions, #62) and appended to the END of the single system message.
            # It is date-only, so the system message is byte-identical all day and
            # remains a stable cacheable prefix. It is intentionally NOT sent as a
            # separate trailing system message: a system message appearing after
            # the latest turn looks like a new interruption, and models would
            # acknowledge it ("The date note doesn't change anything...").
            # Shallow-copy each message: newer LiteLLM rewrites msg["tool_calls"] in
            # place (objects -> dicts), which would otherwise change self.messages.
            messages = [
                {
                    "role": "system",
                    "content": f"{self.system_prompt}\n\n{_get_current_datetime_message()}",
                }
            ] + [dict(m) for m in self.messages]

            # Filter images if BLOCK_IMAGES is enabled (for non-vision models or user preference)
            messages = self.image_handler.filter_images_if_blocked(messages)

            # Apply prompt caching for supported models
            # Check instance variable for dynamically-tested models (application inference profiles)
            if self.prompt_caching_supported:
                messages = _apply_prompt_caching(messages, self.model_id)

            # Use LiteLLM for all providers
            try:
                tools = self._build_tools()
                self.context_manager.set_tools(tools)

                # Use streaming for better UX (with fallback to blocking)
                def make_completion_call(stream: bool = False):
                    kwargs = {
                        "model": self.model_id,
                        "messages": messages,
                        "tools": tools,
                        "tool_choice": "auto",
                        "max_tokens": self.context_manager.output_reserve,  # Fits the context window
                        "timeout": LLM_TIMEOUT,
                        "stream": stream,
                        **self.litellm_kwargs,
                    }

                    # Request usage info in streaming mode (OpenAI-compatible parameter)
                    # Some providers (OpenAI, possibly others) require this to get usage in streaming
                    if stream:
                        kwargs["stream_options"] = {"include_usage": True}

                    return litellm.completion(**kwargs)

                # Check if streaming is enabled (default: True)
                enable_streaming = (
                    os.environ.get("PATCHPAL_STREAM_OUTPUT", "true").lower() == "true"
                )

                if enable_streaming:
                    response = stream_completion(make_completion_call, show_progress=True)
                else:
                    response = make_completion_call(stream=False)

                # Track token usage and cost from this LLM call
                # (last_prompt_tokens is used for reactive context management)
                last_prompt_tokens = self._record_usage(response, kind="turn")

                # Record this request for prompt-cache warming and arm a
                # streaming warm. `messages` already carries the cache_control /
                # cachePoint markers and `tools` is the exact tool list sent, so
                # a replay reads the identical cache entry. Streaming mode keeps
                # the prefix warm across long multi-step (tool-running) turns that
                # would otherwise outlive the TTL between intra-turn round-trips.
                # Best-effort: warming must never turn a successful real call into
                # an error, so any failure here is swallowed.
                if self.cache_warmer is not None and getattr(response, "usage", None):
                    try:
                        self.cache_warmer.record_request(messages, tools, response.usage)
                        self.cache_warmer.arm(warming_streaming=True)
                    except Exception:
                        pass

            except Exception as e:
                # Clean up any pending images before returning error
                self.image_handler.clear_pending_images()
                return f"Error calling model: {e}"

            # Get the assistant's response
            assistant_message = response.choices[0].message

            # Build assistant message dict
            assistant_msg = {
                "role": "assistant",
                "content": assistant_message.content or "",
                "tool_calls": assistant_message.tool_calls
                if hasattr(assistant_message, "tool_calls") and assistant_message.tool_calls
                else None,
            }

            # For gpt-oss and similar reasoning models: capture reasoning_content
            # This is critical for maintaining focus across multiple turns
            # Only capture if PATCHPAL_CAPTURE_REASONING=true (default: true)
            if config.CAPTURE_REASONING:
                # Check multiple reasoning field names (different providers use different names)
                # llama.cpp uses reasoning_content, others use reasoning or reasoning_text
                # Use the first non-empty field to avoid duplication (some providers return multiple)
                # Store which field was used so we can pass it back with the same name (pi-mono approach)
                reasoning_fields = ["reasoning_content", "reasoning", "reasoning_text"]
                captured_reasoning = None
                reasoning_field_name = None

                for field in reasoning_fields:
                    if hasattr(assistant_message, field):
                        value = getattr(assistant_message, field)
                        if value and (isinstance(value, str) and value.strip()):
                            captured_reasoning = value
                            reasoning_field_name = field
                            break

                # Store reasoning content using the original field name (pi-mono approach)
                # This ensures providers that expect specific field names get them back correctly
                if captured_reasoning and reasoning_field_name:
                    assistant_msg[reasoning_field_name] = captured_reasoning

                # For Anthropic extended thinking models: capture thinking_blocks
                # Required for multi-turn tool calling with Anthropic's extended thinking
                if (
                    hasattr(assistant_message, "thinking_blocks")
                    and assistant_message.thinking_blocks
                ):
                    assistant_msg["thinking_blocks"] = assistant_message.thinking_blocks

            # Add assistant message to history
            self.messages.append(assistant_msg)

            # Check if there are tool calls
            if hasattr(assistant_message, "tool_calls") and assistant_message.tool_calls:
                # A non-empty turn succeeded; reset the empty-response retry budget
                empty_response_retries = 0
                # Print explanation text before executing tools (render as markdown)
                if assistant_message.content and assistant_message.content.strip():
                    console = Console()
                    print()  # Blank line before markdown
                    console.print(Markdown(assistant_message.content))
                    print()  # Blank line after markdown

                # Track if any operation was cancelled
                operation_cancelled = False

                # Execute each tool call
                for tool_call in assistant_message.tool_calls:
                    tool_name = tool_call.function.name
                    tool_args_str = tool_call.function.arguments
                    tool_args = {}  # Reset so a parse failure never reuses the previous call's args

                    # Once the user cancels one call (Ctrl-C or "No" at a permission prompt),
                    # skip the rest of this batch instead of prompting for each one. Every call
                    # still gets a tool result, which Bedrock/Anthropic require.
                    if operation_cancelled:
                        self.messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tool_call.id,
                                "name": tool_name,
                                "content": "Skipped: a previous operation in this batch was cancelled by the user.",
                            }
                        )
                        continue

                    # Parse arguments
                    try:
                        tool_args = json.loads(tool_args_str)
                    except json.JSONDecodeError:
                        tool_result = _invalid_arguments_message(tool_name)
                        # Show the start of the raw arguments so malformed calls can be diagnosed
                        raw_preview = str(tool_args_str or "")[:200].replace("\n", "\\n")
                        print(
                            f"\033[1;31m✗ {tool_name}: Invalid arguments\033[0m\n"
                            f"\033[2m   {raw_preview}\033[0m\n",
                            flush=True,
                        )
                        # Repair the stored call so the history stays valid JSON. Some
                        # providers (e.g., LiteLLM's Ollama adapter) re-parse past tool call
                        # arguments on every request, so one malformed call would otherwise
                        # make every later request fail. The tool still isn't run.
                        tool_call.function.arguments = _repair_tool_arguments(tool_args_str)
                    else:
                        # Get the tool function (check custom tools first, then built-in)
                        tool_func = self.custom_tool_funcs.get(tool_name)
                        tool_disabled = False  # Track if tool was disabled

                        # If not a custom tool, check built-in tools with enabled_tools filter
                        if tool_func is None and tool_name in TOOL_FUNCTIONS:
                            # Only execute built-in tool if it's enabled
                            # (enabled_tools=None means all enabled, otherwise check the list)
                            if self.enabled_tools is None or tool_name in self.enabled_tools:
                                tool_func = TOOL_FUNCTIONS.get(tool_name)
                            else:
                                # Tool is not enabled - reject with clear error
                                tool_disabled = True
                                available = (
                                    ", ".join(self.enabled_tools)
                                    if self.enabled_tools
                                    else "none (custom tools only)"
                                )
                                tool_result = f"Error: Tool '{tool_name}' is not enabled. Available built-in tools: {available}"
                                print(
                                    f"\033[1;31m✗ {tool_name}: Tool not enabled\033[0m\n",
                                    flush=True,
                                )

                        # Only mark as unknown if tool wasn't found AND wasn't disabled
                        if tool_func is None and not tool_disabled:
                            tool_result = f"Error: Unknown tool {tool_name}"
                            print(f"\033[1;31m✗ Unknown tool: {tool_name}\033[0m\n", flush=True)

                        # Only execute if we have a function and tool wasn't disabled
                        if tool_func is not None and not tool_disabled:
                            # Show tool call message
                            if tool_name in self.custom_tool_funcs:
                                # Custom tool - show generic message with args
                                args_preview = str(tool_args)[:60]
                                if len(str(tool_args)) > 60:
                                    args_preview += "..."
                                print(
                                    f"\033[2m🔧 {tool_name}({args_preview})\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "read_file":
                                print(
                                    f"\033[2m📖 Reading: {tool_args.get('path', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "read_lines":
                                start = tool_args.get("start_line", "")
                                end = tool_args.get("end_line", start)
                                print(
                                    f"\033[2m📖 Reading lines {start}-{end}: {tool_args.get('path', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "code_structure":
                                print(
                                    f"\033[2m🔍 Analyzing structure: {tool_args.get('path', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "get_repo_map":
                                max_files = tool_args.get("max_files", 100)
                                max_depth = tool_args.get("max_depth")
                                patterns = ""
                                if tool_args.get("include_patterns"):
                                    patterns = (
                                        f" (include: {', '.join(tool_args['include_patterns'])})"
                                    )
                                elif tool_args.get("exclude_patterns"):
                                    patterns = (
                                        f" (exclude: {', '.join(tool_args['exclude_patterns'])})"
                                    )
                                depth_info = f", depth≤{max_depth}" if max_depth is not None else ""
                                print(
                                    f"\033[2m🗺️  Generating repository map (max {max_files} files{depth_info}{patterns})...\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "get_file_info":
                                print(
                                    f"\033[2m📊 Getting info: {tool_args.get('path', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "edit_file":
                                print(
                                    f"\033[2m✏️  Editing: {tool_args.get('path', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "write_file":
                                print(
                                    f"\033[2m📝 Patching: {tool_args.get('path', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "grep":
                                print(
                                    f"\033[2m🔍 Searching: {tool_args.get('pattern', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "find":
                                pattern_desc = tool_args.get("pattern", "*")
                                max_depth = tool_args.get("max_depth")
                                depth_info = (
                                    f" (depth≤{max_depth})" if max_depth is not None else ""
                                )
                                print(
                                    f"\033[2m📂 Finding files: {pattern_desc}{depth_info}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "list_skills":
                                print("\033[2m📋 Listing skills...\033[0m", flush=True)
                            elif tool_name == "use_skill":
                                print(
                                    f"\033[2m⚡ Using skill: {tool_args.get('skill_name', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "web_search":
                                print(
                                    f"\033[2m🌐 Searching web: {tool_args.get('query', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "web_fetch":
                                print(
                                    f"\033[2m🌐 Fetching: {tool_args.get('url', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "run_shell":
                                print(
                                    f"\033[2m⚡ Running: {tool_args.get('cmd', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "todo_add":
                                print(
                                    f"\033[2m✅ Adding TODO: {tool_args.get('description', '')[:50]}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "todo_list":
                                print("\033[2m📋 Listing TODO tasks...\033[0m", flush=True)
                            elif tool_name == "todo_complete":
                                print(
                                    f"\033[2m✓ Completed task #{tool_args.get('task_id', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "todo_update":
                                print(
                                    f"\033[2m📝 Updating task #{tool_args.get('task_id', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "todo_remove":
                                print(
                                    f"\033[2m🗑️  Removing task #{tool_args.get('task_id', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "todo_clear":
                                clear_type = (
                                    "completed" if tool_args.get("completed_only", True) else "all"
                                )
                                print(
                                    f"\033[2m🧹 Clearing {clear_type} TODO tasks...\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "ask_user":
                                print(
                                    "\033[2m❓ Asking user a question...\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_navigate":
                                print(
                                    f"\033[2m🌐 Browser navigating: {tool_args.get('url', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_click":
                                print(
                                    f"\033[2m🖱️  Browser clicking: {tool_args.get('selector', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_fill":
                                print(
                                    f"\033[2m⌨️  Browser filling: {tool_args.get('selector', '')}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_screenshot":
                                print(
                                    f"\033[2m📸 Browser screenshot: {tool_args.get('path', '') or 'default path'}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_get_text":
                                print(
                                    "\033[2m📄 Browser extracting page text...\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_get_html":
                                print(
                                    "\033[2m📋 Browser extracting HTML source...\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_scroll":
                                direction = tool_args.get("direction", "down")
                                selector = tool_args.get("selector", "")
                                if selector:
                                    scroll_desc = f"to '{selector}'"
                                else:
                                    scroll_desc = direction
                                print(
                                    f"\033[2m📜 Browser scrolling {scroll_desc}...\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_execute_script":
                                script_preview = tool_args.get("script", "")[:50]
                                if len(tool_args.get("script", "")) > 50:
                                    script_preview += "..."
                                print(
                                    f"\033[2m⚡ Browser executing script: {script_preview}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_wait":
                                selector = tool_args.get("selector", "")
                                if selector:
                                    wait_desc = f"for '{selector}'"
                                else:
                                    wait_desc = f"{tool_args.get('milliseconds', 1000)}ms"
                                print(
                                    f"\033[2m⏳ Browser waiting {wait_desc}...\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_close":
                                print(
                                    "\033[2m🚪 Closing browser...\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_list_frames":
                                print(
                                    "\033[2m🖼️  Browser listing frames...\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_switch_frame":
                                frame_info = ""
                                if "index" in tool_args and tool_args["index"] is not None:
                                    frame_info = f"index {tool_args['index']}"
                                elif "name" in tool_args and tool_args["name"] is not None:
                                    frame_info = f"'{tool_args['name']}'"
                                else:
                                    frame_info = "main page"
                                print(
                                    f"\033[2m🖼️  Browser switching to frame: {frame_info}\033[0m",
                                    flush=True,
                                )
                            elif tool_name == "browser_dismiss_modals":
                                print(
                                    "\033[2m🚫 Browser dismissing modals...\033[0m",
                                    flush=True,
                                )
                            else:
                                # Check if this is an MCP tool by looking for __mcp_server__ attribute
                                if hasattr(tool_func, "__mcp_server__"):
                                    server_name = tool_func.__mcp_server__
                                    short_tool_name = (
                                        tool_name.split("_", 1)[1]
                                        if "_" in tool_name
                                        else tool_name
                                    )
                                    print(
                                        f"\033[2m🔌 MCP [{server_name}]: {short_tool_name}...\033[0m",
                                        flush=True,
                                    )

                            # Execute the tool (permission checks happen inside the tool)
                            try:
                                # Filter tool_args to only include parameters the function accepts
                                sig = inspect.signature(tool_func)
                                valid_params = set(sig.parameters.keys())

                                # Skip filtering if function uses **kwargs (like MCP tools)
                                # Check if any parameter is VAR_KEYWORD (**kwargs)
                                has_var_keyword = any(
                                    p.kind == inspect.Parameter.VAR_KEYWORD
                                    for p in sig.parameters.values()
                                )

                                if has_var_keyword:
                                    # Don't filter - pass all args through
                                    filtered_args = tool_args
                                else:
                                    # Filter to only valid parameters
                                    filtered_args = {
                                        k: v for k, v in tool_args.items() if k in valid_params
                                    }

                                # Coerce types for parameters (Ollama sometimes passes strings)
                                for param_name, param in sig.parameters.items():
                                    if param_name in filtered_args:
                                        expected_type = param.annotation
                                        actual_value = filtered_args[param_name]

                                        # Convert strings to expected types
                                        if expected_type is int and isinstance(actual_value, str):
                                            filtered_args[param_name] = int(actual_value)
                                        elif expected_type is bool and isinstance(
                                            actual_value, str
                                        ):
                                            filtered_args[param_name] = actual_value.lower() in (
                                                "true",
                                                "1",
                                                "yes",
                                            )

                                # Silently filter out invalid args (models sometimes hallucinate parameters)

                                # Show arguments for MCP tools (for debugging)
                                if (
                                    tool_name.startswith("huggingface_")
                                    or "_mcp_" in tool_name
                                    or tool_name.startswith("mcp_")
                                ):
                                    args_str = ", ".join(
                                        [f"{k}={repr(v)[:50]}" for k, v in filtered_args.items()]
                                    )
                                    if args_str:
                                        print(f"\033[2m   → Args: {args_str}\033[0m")
                                    else:
                                        print("\033[2m   → Args: (none)\033[0m")

                                tool_result = tool_func(**filtered_args)
                            except Exception as e:
                                tool_result = f"Error executing {tool_name}: {e}"
                                print(f"\033[1;31m✗ {tool_name}: {e}\033[0m\n", flush=True)

                    # Add tool result to messages
                    result_str = str(tool_result)
                    result_size = len(result_str)

                    # Track URLs from tool results (for web_fetch security)
                    if not config.ALLOW_DYNAMIC_URLS:
                        from patchpal.tools.web_tools import get_url_tracker

                        get_url_tracker().add_urls_from_text(result_str)

                    # Check if result contains an image (IMAGE_DATA format)
                    # Images bypass truncation and are formatted as multimodal content
                    image_data = self.image_handler.parse_image_data(result_str)
                    multimodal_data = (
                        None if image_data else self.image_handler.parse_multimodal_data(result_str)
                    )
                    is_image_result = False

                    if multimodal_data:
                        # Document text plus images (read_file with include_images)
                        doc_text, doc_images = multimodal_data
                        _, max_output_chars = self._tool_output_limits()
                        if len(doc_text) > max_output_chars:
                            doc_text = (
                                doc_text[:max_output_chars]
                                + f"\n\n... text truncated to {max_output_chars:,} characters "
                                f"(was {len(doc_text):,}). Use the pages parameter to read "
                                f"specific pages ...\n"
                            )
                        self.image_handler.add_multimodal_tool_result(
                            self.messages, tool_call.id, tool_name, doc_text, doc_images
                        )
                        is_image_result = True
                    elif image_data:
                        # Handle image result based on provider
                        mime, b64_data = image_data
                        if self.image_handler.is_openai_model():
                            self.image_handler._add_image_tool_result_openai(
                                self.messages, tool_call.id, tool_name, mime, b64_data
                            )
                        else:
                            self.image_handler._add_image_tool_result_anthropic(
                                self.messages, tool_call.id, tool_name, mime, b64_data
                            )
                        is_image_result = True
                    else:
                        # Apply universal output limits to text results
                        lines = result_str.split("\n")
                        total_lines = len(lines)
                        max_output_lines, max_output_chars = self._tool_output_limits()

                        # Check if output exceeds universal limits
                        if total_lines > max_output_lines or result_size > max_output_chars:
                            truncated_by_lines = total_lines > max_output_lines
                            truncated_by_chars = result_size > max_output_chars

                            # Truncate to limits
                            truncated_lines = lines[:max_output_lines]
                            truncated_str = "\n".join(truncated_lines)

                            # Also enforce character limit
                            if len(truncated_str) > max_output_chars:
                                truncated_str = truncated_str[:max_output_chars]

                            removed_lines = total_lines - len(truncated_str.split("\n"))

                            if truncated_by_lines:
                                truncation_note = f"\n\n... {removed_lines:,} lines truncated ({total_lines:,} total lines) ...\n\n"
                            else:
                                truncation_note = f"\n\n... output truncated to {max_output_chars:,} characters (was {result_size:,}) ...\n\n"

                            # Add helpful hint message
                            hint = truncation_note + self._truncation_hint(
                                tool_name,
                                tool_args if isinstance(tool_args, dict) else {},
                                truncated_str,
                                max_output_lines,
                                max_output_chars,
                            )

                            result_str = truncated_str + hint
                            if truncated_by_lines:
                                print(
                                    f"\033[1;33m⚠️  Tool output truncated: {total_lines:,} lines → {max_output_lines:,} lines\033[0m"
                                )
                            elif truncated_by_chars:
                                print(
                                    f"\033[1;33m⚠️  Tool output truncated: {result_size:,} chars → {max_output_chars:,} chars\033[0m"
                                )

                        # Add truncated/normal text result to messages
                        self.messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tool_call.id,
                                "name": tool_name,
                                "content": result_str,
                            }
                        )

                    # is_image_result already set above

                    # Show tool result summary (always visible for better debugging)
                    if not is_image_result and (
                        tool_name.startswith("huggingface_")
                        or "_mcp_" in tool_name
                        or tool_name.startswith("mcp_")
                    ):
                        result_preview = result_str[:100].replace("\n", " ")
                        if len(result_str) > 100:
                            result_preview += "..."
                        print(
                            f"\033[2m   → Result: {len(result_str)} chars | {result_preview}\033[0m"
                        )

                    # Check if operation was cancelled by user
                    # Use exact match to avoid false positives from file contents
                    if str(tool_result).strip() == "Operation cancelled by user.":
                        operation_cancelled = True

                # If any operation was cancelled, return now (after all tool results are added)
                # This ensures Bedrock gets all expected tool results before we exit
                if operation_cancelled:
                    return "Operation cancelled by user."

                # Proactive pruning: If enabled and tool outputs exceed PRUNE_PROTECT threshold,
                # summarize old outputs now (before hitting COMPACT_THRESHOLD, default 80%)
                # This keeps context lean and reduces tokens in subsequent API calls
                if self.context_manager.ENABLE_PROACTIVE_PRUNING:
                    tool_output_tokens = sum(
                        self.context_manager.estimator.estimate_message_tokens(msg)
                        for msg in self.messages
                        if msg.get("role") == "tool"
                    )

                    if tool_output_tokens > self.context_manager.PRUNE_PROTECT:
                        # Use intelligent summarization for proactive pruning
                        pruned_messages, tokens_saved = self.context_manager.prune_tool_outputs(
                            self.messages, intelligent=True
                        )
                        if tokens_saved > 0:
                            self.messages = pruned_messages
                            print(
                                f"\033[2m   💡 Proactively summarized old tool outputs (saved ~{tokens_saved:,} tokens)\033[0m"
                            )

                # Check if context window needs compaction after tool results are added
                # This prevents context from ballooning within a single turn (e.g., reading large files)
                # Use reactive approach (actual token count) if available, fallback to estimation
                if self.enable_auto_compact and self.context_manager.needs_compaction(
                    self.messages, actual_prompt_tokens=last_prompt_tokens
                ):
                    self._perform_auto_compaction()
                    stop_message = self._should_stop_turn()
                    if stop_message:
                        return stop_message

                # Continue loop to let agent process tool results
                continue
            else:
                # No tool calls, agent is done
                # Check if we need compaction before returning (final response might be large)
                # Use reactive approach (actual token count) if available, fallback to estimation
                if self.enable_auto_compact and self.context_manager.needs_compaction(
                    self.messages, actual_prompt_tokens=last_prompt_tokens
                ):
                    self._perform_auto_compaction()

                # Return content if available, otherwise indicate model didn't respond
                if assistant_message.content:
                    return assistant_message.content
                else:
                    # Model returned no content and no tool calls.
                    # This happens intermittently with some local models
                    # (e.g., GPT-OSS-120B on vLLM) due to harmony-format parsing
                    # hiccups. Because the failure is probabilistic, retry the turn
                    # a bounded number of times before giving up.
                    if empty_response_retries < empty_response_max_retries:
                        empty_response_retries += 1
                        # Drop the empty assistant message so it doesn't pollute history
                        if self.messages and self.messages[-1] is assistant_msg:
                            self.messages.pop()
                        print(
                            f"\033[2m↻ Empty response from model; retrying "
                            f"({empty_response_retries}/{empty_response_max_retries})...\033[0m",
                            flush=True,
                        )
                        continue

                    # Retries exhausted: surface the honest failure.
                    # Using "NO_RESPONSE:" prefix for programmatic detection.
                    return "NO_RESPONSE: Model returned empty response. Try rephrasing your request or type 'continue' to prompt again."

        # Max iterations reached
        return (
            f"Maximum iterations ({max_iterations}) reached. Task may be incomplete.\n\n"
            "💡 Tip: Type 'continue' or 'please continue' to resume where I left off, "
            "or set PATCHPAL_MAX_ITERATIONS=<large #> as environment variable."
        )


def create_agent(
    model_id: str = DEFAULT_MODEL,
    custom_tools: Optional[List[Callable]] = None,
    enabled_tools: Optional[List[str]] = None,
    litellm_kwargs: Optional[Dict[str, Any]] = None,
    on_usage: Optional[UsageCallback] = None,
) -> PatchPalAgent:
    """Create and return a PatchPal agent.

    Args:
        model_id: LiteLLM model identifier (default: patchpal.config.DEFAULT_MODEL)
        custom_tools: Optional list of Python functions to use as custom tools.
                     Each function should have type hints and a docstring.
        enabled_tools: Optional list of tool names to enable (whitelist). If provided,
                      only these built-in tools will be available. Custom tools are
                      always added. Takes precedence over PATCHPAL_ENABLED_TOOLS
                      environment variable.
                      Example: ["read_file", "edit_file", "run_shell"]
        litellm_kwargs: Optional dict of extra parameters to pass to litellm.completion()
                       (e.g., {"reasoning_effort": "high"} for reasoning models)
        on_usage: Optional callback called once per LLM call (main loop and compaction)
                 with a JSON-serializable dict:
                 kind ("turn" or "compaction"), call_index (1-based, same as
                 total_llm_calls), model, prompt_tokens, completion_tokens,
                 cache_read_tokens, cache_creation_tokens, and cost (0.0 if unknown).
                 Missing values are 0. prompt_tokens already includes cached tokens
                 (cache reads and writes for Anthropic/Bedrock, cached_tokens for
                 OpenAI), so uncached input is
                 prompt_tokens - cache_read_tokens - cache_creation_tokens.
                 Exceptions raised by the callback are printed to stderr and ignored.

    Returns:
        A configured PatchPalAgent instance

    Example:
        def calculator(x: int, y: int) -> str:
            '''Add two numbers.

            Args:
                x: First number
                y: Second number
            '''
            return str(x + y)

        agent = create_agent(custom_tools=[calculator])
        response = agent.run("What's 5 + 3?")

        # Limit to read-only tools
        agent = create_agent(
            enabled_tools=["read_file", "read_lines", "code_structure"]
        )

        # With reasoning model
        agent = create_agent(
            model_id="ollama_chat/gpt-oss:120b",
            litellm_kwargs={"reasoning_effort": "high"}
        )

        # Log each LLM call's usage as a JSON line
        import json
        agent = create_agent(on_usage=lambda u: print(json.dumps(u), flush=True))
    """
    # Reset session todos for new session
    from patchpal.tools import reset_session_todos

    reset_session_todos()

    return PatchPalAgent(
        model_id=model_id,
        custom_tools=custom_tools,
        enabled_tools=enabled_tools,
        litellm_kwargs=litellm_kwargs,
        on_usage=on_usage,
    )
