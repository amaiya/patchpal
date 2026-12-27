"""Structured output: validate an agent's final answer against a Pydantic model or type.

Used by ``agent.run(task, output_type=MyModel)``. The schema is appended to the task, the
final answer is parsed as JSON and validated, and on failure the validation error is sent
back to the model for a retry. This works with any agent type (function calling, tiny,
ReAct) because it only relies on the final text answer.
"""

import json
import re
from typing import Any, Callable, List, Optional

from pydantic import TypeAdapter, ValidationError

DEFAULT_OUTPUT_RETRIES = 2

_FENCE_RE = re.compile(r"```(?:json)?\s*\n?(.*?)```", re.DOTALL | re.IGNORECASE)


class OutputValidationError(ValueError):
    """Raised when the agent's final answer can't be validated against ``output_type``.

    Attributes:
        raw_output: The last final answer returned by the agent.
        error: The last parse/validation error message.
    """

    def __init__(self, message: str, raw_output: str, error: str):
        super().__init__(message)
        self.raw_output = raw_output
        self.error = error


def _type_name(output_type: Any) -> str:
    return getattr(output_type, "__name__", None) or str(output_type)


def build_output_instructions(output_type: Any) -> str:
    """Instructions appended to the user's task describing the required output format."""
    schema = TypeAdapter(output_type).json_schema()
    return (
        "\n\n---\n"
        "When you have finished the task, your final answer must be ONLY a JSON value that "
        "matches this JSON Schema (no other text; a ```json code block is fine):\n"
        f"```json\n{json.dumps(schema, indent=2)}\n```"
    )


def build_retry_message(error: str) -> str:
    """Follow-up message sent when the final answer fails validation."""
    if len(error) > 2000:
        error = error[:2000] + "\n... (truncated)"
    return (
        "Your final answer could not be validated against the required JSON Schema:\n"
        f"{error}\n\n"
        "Reply with ONLY the corrected JSON value matching the schema. Do not call tools "
        "unless you need more information."
    )


def _json_candidates(text: str) -> List[str]:
    """Candidate JSON strings found in ``text``, most likely first."""
    candidates = []
    stripped = text.strip()
    if stripped:
        candidates.append(stripped)

    # Fenced code blocks (last block first: the final answer usually comes last)
    for block in reversed(_FENCE_RE.findall(text)):
        block = block.strip()
        if block:
            candidates.append(block)

    # Bare top-level JSON objects/arrays embedded in prose (skip past decoded spans so
    # nested values aren't tried on their own and the scan stays linear-ish)
    decoder = json.JSONDecoder()
    i = 0
    while i < len(text):
        if text[i] in "{[":
            try:
                _, end = decoder.raw_decode(text, i)
            except ValueError:
                i += 1
                continue
            candidates.append(text[i:end])
            i = end
        else:
            i += 1

    # De-duplicate while preserving order
    seen = set()
    return [c for c in candidates if not (c in seen or seen.add(c))]


def _format_errors(e: ValidationError) -> str:
    """Summarize validation errors as ``location: message`` lines.

    Deliberately omits ``input_value`` and Pydantic's docs URLs: the error is sent back to
    the model as a user message, and echoing model-generated content there would let it
    launder text (e.g., URLs past the dynamic-URL check) into "user" input.
    """
    lines = []
    for err in e.errors(include_url=False, include_input=False, include_context=False):
        loc = ".".join(str(p) for p in err.get("loc", ())) or "(root)"
        lines.append(f"- {loc}: {err.get('msg', 'invalid')}")
    return "\n".join(lines)


def parse_output(text: str, output_type: Any) -> Any:
    """Parse and validate ``text`` as ``output_type``.

    Raises:
        ValueError: If no candidate validates (message describes the most relevant error).
    """
    adapter = TypeAdapter(output_type)
    schema_error: Optional[str] = None  # valid JSON that didn't match the schema
    syntax_error: Optional[str] = None  # not valid JSON at all
    for candidate in _json_candidates(text or ""):
        try:
            return adapter.validate_json(candidate)
        except ValidationError as e:
            if all(err.get("type") == "json_invalid" for err in e.errors()):
                syntax_error = syntax_error or f"Invalid JSON:\n{_format_errors(e)}"
            else:
                schema_error = schema_error or _format_errors(e)
    # A schema mismatch is more useful to the model than a JSON syntax error
    if schema_error:
        raise ValueError(schema_error)
    if syntax_error and any(ch in (text or "") for ch in "{["):
        raise ValueError(syntax_error)
    raise ValueError("No JSON value found in the final answer.")


def run_structured(
    run_turn: Callable[[str, bool], str],
    user_message: str,
    output_type: Any,
    max_retries: Optional[int] = None,
) -> Any:
    """Run an agent turn and return the final answer validated as ``output_type``.

    Args:
        run_turn: ``run_turn(message, is_retry)`` runs one agent turn and returns the final
            text. ``is_retry`` is True for retry messages, which are generated from model
            output and must not be treated as user-provided (e.g., for URL tracking).
        user_message: The user's task.
        output_type: A Pydantic model or any type supported by ``pydantic.TypeAdapter``.
        max_retries: Extra attempts after a validation failure (default: 2).

    Raises:
        OutputValidationError: If the answer still fails validation after all retries.
    """
    if max_retries is None:
        max_retries = DEFAULT_OUTPUT_RETRIES
    max_retries = max(0, max_retries)

    message = user_message + build_output_instructions(output_type)
    for attempt in range(max_retries + 1):
        raw = run_turn(message, attempt > 0)
        try:
            return parse_output(raw, output_type)
        except ValueError as e:
            error = str(e)
        if attempt < max_retries:
            message = build_retry_message(error)

    raise OutputValidationError(
        f"Final answer did not match {_type_name(output_type)} after "
        f"{max_retries + 1} attempt(s): {error}",
        raw_output=raw,
        error=error,
    )
