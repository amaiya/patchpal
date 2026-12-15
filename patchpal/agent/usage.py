"""Per-call usage records for the optional ``on_usage`` hook.

Each LLM call made by an agent can be reported to a user-supplied callback as a plain
dict (JSON-serializable, no LiteLLM objects). See ``build_usage_record`` for the fields.
"""

import sys
from typing import Any, Callable, Dict, Optional

UsageCallback = Callable[[Dict[str, Any]], None]


def is_openai_model_id(model_id: str) -> bool:
    """Whether a model id refers to an OpenAI model (same check as PatchPalAgent)."""
    model_lower = model_id.lower()
    return "openai" in model_lower or "gpt" in model_lower or model_id.startswith("openai/")


def _as_int(value: Any) -> int:
    """Return value as an int, or 0 if it's missing or not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def build_usage_record(
    response: Any, kind: str, call_index: int, model: str, cost: Any, openai_model: bool
) -> Dict[str, Any]:
    """Build the dict passed to an ``on_usage`` hook for one LLM call.

    Args:
        response: LiteLLM response (may lack ``usage``)
        kind: Call site: "turn" (main loop) or "compaction"
        call_index: The agent's total_llm_calls after counting this call
        model: Model id
        cost: Cost returned by the agent's cost calculation
        openai_model: Whether to read OpenAI's prompt_tokens_details.cached_tokens

    Returns:
        Dict with kind, call_index, model, prompt_tokens, completion_tokens,
        cache_read_tokens, cache_creation_tokens and cost. Missing values are 0.
    """
    usage = getattr(response, "usage", None)
    prompt_tokens = _as_int(getattr(usage, "prompt_tokens", 0))
    completion_tokens = _as_int(getattr(usage, "completion_tokens", 0))
    cache_creation_tokens = _as_int(getattr(usage, "cache_creation_input_tokens", 0))
    cache_read_tokens = _as_int(getattr(usage, "cache_read_input_tokens", 0))
    if not cache_read_tokens and openai_model:
        details = getattr(usage, "prompt_tokens_details", None)
        cache_read_tokens = _as_int(getattr(details, "cached_tokens", 0))

    return {
        "kind": kind,
        "call_index": int(call_index),
        "model": str(model),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_creation_tokens": cache_creation_tokens,
        "cost": float(cost)
        if isinstance(cost, (int, float)) and not isinstance(cost, bool)
        else 0.0,
    }


def report_usage(
    callback: Optional[UsageCallback],
    response: Any,
    kind: str,
    call_index: int,
    model: str,
    cost: Any,
    openai_model: bool,
) -> None:
    """Build a usage record and pass it to the hook, if one is set.

    Errors (in building the record or in the hook) print a one-line warning to stderr
    and never stop the run.
    """
    if callback is None:
        return
    try:
        callback(build_usage_record(response, kind, call_index, model, cost, openai_model))
    except Exception as e:
        print(f"Warning: on_usage callback failed: {type(e).__name__}: {e}", file=sys.stderr)
