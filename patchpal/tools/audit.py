"""Enhanced audit logging for compliance with enterprise logging requirements.

This module provides structured JSON-based audit logging with:
- Unique session identifiers
- User identity tracking
- Action approval/rejection logging
- Structured format for easy parsing
- Tamper-evidence via cryptographic hash-chaining (SHA-256)

Each log entry contains:
- A hash of its own contents
- The hash of the previous entry (creating an immutable chain)

This makes logs tamper-evident: modifying any entry breaks the chain.
Each session's chain ends with a SESSION_END entry (logged at exit if not
logged earlier), so entries cut off the end of a session are detected too.
"""

import atexit
import hashlib
import json
import os
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Optional

from patchpal.config import config

# Session ID - generated once per agent session
_session_id: Optional[str] = None

# Previous entry hash for chain verification
_prev_hash: Optional[str] = None

# Event type of the last entry logged, so SESSION_END can be added at exit if missing
_last_event_type: Optional[str] = None
_atexit_registered = False


def _compute_hash(entry: dict) -> str:
    """Compute SHA-256 hash of a log entry.

    Args:
        entry: Log entry dictionary (without hash field)

    Returns:
        Hex-encoded SHA-256 hash
    """
    # Create canonical JSON (sorted keys, no whitespace)
    canonical = json.dumps(entry, sort_keys=True, separators=(",", ":"))

    # Compute SHA-256 hash
    hash_obj = hashlib.sha256(canonical.encode("utf-8"))

    return hash_obj.hexdigest()


def _log_entry(entry: dict):
    """Log an entry with hash-chaining.

    This centralizes the hash-chaining logic:
    - Adds prev_hash from previous entry
    - Computes hash of this entry
    - Updates prev_hash for next entry
    - Logs as JSON

    Args:
        entry: Log entry dictionary (without prev_hash/hash fields)
    """
    if not config.AUDIT_LOG:
        return

    from patchpal.tools.common import audit_logger

    # Make sure the chain ends with SESSION_END, even if the CLI's own
    # SESSION_END is skipped (SDK use, exceptions)
    global _prev_hash, _last_event_type, _atexit_registered
    if not _atexit_registered:
        atexit.register(_log_session_end_at_exit)
        _atexit_registered = True
    _last_event_type = entry.get("event_type")

    # Add previous hash for chain
    if _prev_hash is not None:
        entry["prev_hash"] = _prev_hash

    # Compute hash of this entry
    entry_hash = _compute_hash(entry)
    entry["hash"] = entry_hash

    # Update prev_hash for next entry
    _prev_hash = entry_hash

    # Log as JSON
    audit_logger.info(json.dumps(entry))


def verify_hash_chain(entries: list[dict]) -> tuple[bool, Optional[str]]:
    """Verify the hash chain of log entries.

    Args:
        entries: List of log entry dictionaries (must include 'hash' and 'prev_hash' fields)

    Returns:
        Tuple of (is_valid, error_message)
        - (True, None) if chain is valid
        - (False, error_message) if chain is broken
    """
    if not entries:
        return True, None

    prev_hash = None

    for i, entry in enumerate(entries):
        # Check if entry has required hash field
        if "hash" not in entry:
            return False, f"Entry {i} missing 'hash' field"

        # Extract hash and prev_hash
        stored_hash = entry.pop("hash")
        stored_prev_hash = entry.get("prev_hash")

        # First entry should have no prev_hash (SESSION_START)
        if i == 0:
            if stored_prev_hash is not None:
                entry["hash"] = stored_hash  # Restore
                return False, "Entry 0 (SESSION_START) should not have 'prev_hash'"
        else:
            # Subsequent entries must have prev_hash matching previous entry
            if stored_prev_hash != prev_hash:
                entry["hash"] = stored_hash  # Restore
                return (
                    False,
                    f"Entry {i}: prev_hash mismatch (expected {prev_hash[:8]}..., got {stored_prev_hash[:8] if stored_prev_hash else None}...)",
                )

        # Compute expected hash
        expected_hash = _compute_hash(entry)

        # Restore hash to entry
        entry["hash"] = stored_hash

        # Verify hash matches
        if stored_hash != expected_hash:
            return (
                False,
                f"Entry {i}: hash mismatch (expected {expected_hash[:8]}..., got {stored_hash[:8]}...)",
            )

        # Update prev_hash for next iteration
        prev_hash = stored_hash

    return True, None


def verify_audit_log(log_file) -> list[dict]:
    """Verify every session's hash chain in an audit log, including rotated files.

    Reads ``log_file`` and its rotated backups (``audit.log.3`` oldest, then
    ``.2``, ``.1``, then ``audit.log``), skips plain-text lines, and checks each
    session's chain. A session whose last chained entry isn't SESSION_END was
    cut off (by truncation, a crash, or because it's still running).

    Args:
        log_file: Path to audit.log

    Returns:
        One dict per chain with ``session_id``, ``entries`` (count), and
        ``status``: "ok", "incomplete" (no SESSION_END at the end), or
        "broken" (with an ``error`` message)
    """
    log_file = Path(log_file)
    backups = sorted(
        log_file.parent.glob(log_file.name + ".*"),
        key=lambda p: int(p.suffix[1:]) if p.suffix[1:].isdigit() else 0,
        reverse=True,
    )

    # session ID -> chains. Older PatchPal versions restarted the chain at each
    # SESSION_START (with no prev_hash), so split there to verify those logs too.
    chains: dict[str, list[list[dict]]] = defaultdict(list)
    for path in backups + [log_file]:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            _, sep, msg = line.partition(" - INFO - ")
            if not (sep and msg.startswith("{")):
                continue  # plain-text lines aren't hash-chained
            try:
                entry = json.loads(msg)
            except json.JSONDecodeError:
                continue
            if "session_id" not in entry or "hash" not in entry:
                continue
            session = chains[entry["session_id"]]
            if not session or (
                entry.get("event_type") == "SESSION_START" and "prev_hash" not in entry
            ):
                session.append([])
            session[-1].append(entry)

    results = []
    for session_id, session_chains in chains.items():
        for chain in session_chains:
            ok, error = verify_hash_chain(chain)
            result = {"session_id": session_id, "entries": len(chain)}
            if not ok:
                result.update(status="broken", error=error)
            elif chain[-1].get("event_type") != "SESSION_END":
                result.update(status="incomplete", error="last entry is not SESSION_END")
            else:
                result["status"] = "ok"
            results.append(result)
    return results


def reset_prev_hash():
    """Reset previous hash (for testing or new sessions)."""
    global _prev_hash
    _prev_hash = None


def get_session_id() -> str:
    """Get or create session ID for this agent run.

    Returns:
        UUID string identifying this session
    """
    global _session_id
    if _session_id is None:
        _session_id = str(uuid.uuid4())
    return _session_id


def reset_session_id():
    """Reset session ID (for testing or new sessions)."""
    global _session_id
    _session_id = None


def get_user_identity() -> str:
    """Get user identity from environment.

    PATCHPAL_AUDIT_USER comes first, so patchpal-sandbox can pass in the host
    user name (the container itself runs as root with no USER set).

    Returns:
        Username from environment or 'unknown'
    """
    # Try multiple environment variables for cross-platform compatibility
    return (
        os.environ.get("PATCHPAL_AUDIT_USER")
        or os.environ.get("USER")
        or os.environ.get("USERNAME")
        or os.environ.get("LOGNAME")
        or "unknown"
    )


def log_action_blocked(
    tool_name: str,
    description: str,
    reason: str,
    pattern: Optional[str] = None,
    context: Optional[dict] = None,
    operation_num: Optional[int] = None,
):
    """Log a blocked/rejected action.

    Args:
        tool_name: Name of the tool (e.g., 'run_shell', 'write_file')
        description: Human-readable description of the action
        reason: Why the action was blocked (e.g., 'user_rejected', 'dangerous_command', 'sensitive_file')
        pattern: Optional pattern that was blocked (e.g., command pattern, file path)
        context: Optional additional context dictionary
        operation_num: Optional operation number linking this event to the
            corresponding TOOL_EXECUTION and ACTION_RESULT entries
    """
    entry = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "session_id": get_session_id(),
        "user": get_user_identity(),
        "event_type": "ACTION_BLOCKED",
        "tool_name": tool_name,
        "description": description,
        "reason": reason,
        "outcome": "rejected",
    }

    if pattern:
        entry["pattern"] = pattern

    if context:
        entry["context"] = context

    if operation_num is not None:
        entry["operation_num"] = operation_num

    _log_entry(entry)


def log_action_approved(
    tool_name: str,
    description: str,
    approval_type: str = "user_approved",
    pattern: Optional[str] = None,
    context: Optional[dict] = None,
    operation_num: Optional[int] = None,
):
    """Log an approved action.

    Args:
        tool_name: Name of the tool
        description: Human-readable description of the action
        approval_type: Type of approval (e.g., 'user_approved', 'session_granted', 'auto_granted')
        pattern: Optional pattern that was approved
        context: Optional additional context dictionary
        operation_num: Optional operation number linking this event to the
            corresponding TOOL_EXECUTION and ACTION_RESULT entries
    """
    entry = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "session_id": get_session_id(),
        "user": get_user_identity(),
        "event_type": "ACTION_APPROVED",
        "tool_name": tool_name,
        "description": description,
        "approval_type": approval_type,
        "outcome": "approved",
    }

    if pattern:
        entry["pattern"] = pattern

    if context:
        entry["context"] = context

    if operation_num is not None:
        entry["operation_num"] = operation_num

    _log_entry(entry)


def log_action_result(
    tool_name: str,
    description: str,
    success: bool,
    error: Optional[str] = None,
    context: Optional[dict] = None,
    operation_num: Optional[int] = None,
):
    """Log the result of an action execution.

    Args:
        tool_name: Name of the tool
        description: Human-readable description of the action
        success: Whether the action succeeded
        error: Optional error message if action failed
        context: Optional additional context dictionary
        operation_num: Optional operation number linking this event to the
            corresponding TOOL_EXECUTION and ACTION_APPROVED/BLOCKED entries
    """
    entry = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "session_id": get_session_id(),
        "user": get_user_identity(),
        "event_type": "ACTION_RESULT",
        "tool_name": tool_name,
        "description": description,
        "outcome": "success" if success else "error",
    }

    if error:
        entry["error"] = error

    if context:
        entry["context"] = context

    if operation_num is not None:
        entry["operation_num"] = operation_num

    _log_entry(entry)


def log_session_start(agent_type: str = "function_calling", model: str = "unknown"):
    """Log the start of a new agent session.

    All agents created in one process share a session ID and a single hash
    chain, so a later agent start continues the chain rather than resetting it.

    Args:
        agent_type: Type of agent (e.g., 'function_calling', 'react')
        model: Model identifier being used
    """
    entry = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "session_id": get_session_id(),
        "user": get_user_identity(),
        "event_type": "SESSION_START",
        "agent_type": agent_type,
        "model": model,
    }

    _log_entry(entry)


def log_session_end(total_operations: int = 0, success: bool = True, outcome: Optional[str] = None):
    """Log the end of an agent session.

    Args:
        total_operations: Total number of operations performed
        success: Whether the session completed successfully
        outcome: Optional outcome overriding the one derived from ``success``
    """
    entry = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "session_id": get_session_id(),
        "user": get_user_identity(),
        "event_type": "SESSION_END",
        "total_operations": total_operations,
        "outcome": outcome or ("success" if success else "error"),
    }

    _log_entry(entry)


def _log_session_end_at_exit():
    """Log SESSION_END at process exit if the last entry logged isn't one.

    Covers SDK use and exits that skip the CLI's own SESSION_END (e.g.,
    exceptions). A process killed outright (e.g., SIGKILL) can't log it, and
    its session is reported as incomplete by verify_audit_log().
    """
    if _last_event_type in (None, "SESSION_END"):
        return
    try:
        from patchpal.tools.common import get_operation_count

        log_session_end(total_operations=get_operation_count(), outcome="exit")
    except Exception:
        pass  # Don't fail at exit if audit logging fails


def log_user_prompt(prompt: str):
    """Log a user prompt/message.

    Args:
        prompt: The user's prompt/request
    """
    # Truncate very long prompts for logging (unless full logging is enabled)
    max_length = 1000
    if not config.AUDIT_LOG_FULL and len(prompt) > max_length:
        prompt = prompt[:max_length] + "... (truncated)"

    entry = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "session_id": get_session_id(),
        "user": get_user_identity(),
        "event_type": "USER_PROMPT",
        "prompt": prompt,
    }

    _log_entry(entry)


def log_agent_response(response: str, success: bool = True):
    """Log an agent response.

    Args:
        response: The agent's response
        success: Whether the response was successful
    """
    # Truncate very long responses for logging (unless full logging is enabled)
    max_length = 1000
    if not config.AUDIT_LOG_FULL and len(response) > max_length:
        response = response[:max_length] + "... (truncated)"

    entry = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "session_id": get_session_id(),
        "user": get_user_identity(),
        "event_type": "AGENT_RESPONSE",
        "response": response,
        "outcome": "success" if success else "error",
    }

    _log_entry(entry)


def audited_run(run, user_message: str, audit_prompt: Optional[str] = None):
    """Call ``run()`` (one agent turn), logging the prompt before it and the response
    after it (or the error, which is then re-raised).

    Used by the agents' ``run()``, so the CLI, autopilot and Python SDK use all log
    prompts and responses. ``audit_prompt`` is what to log as the prompt instead of
    ``user_message`` (the CLI logs "/skill args", not the expanded skill). Logging never
    breaks the run.

    Args:
        run: Zero-argument callable that runs the turn and returns its result
        user_message: The message the agent is given
        audit_prompt: What to log as the prompt (default: ``user_message``)

    Returns:
        Whatever ``run()`` returns
    """
    try:
        log_user_prompt(user_message if audit_prompt is None else audit_prompt)
    except Exception:
        pass
    try:
        result = run()
    except Exception as e:
        try:
            log_agent_response(f"Error: {e}", success=False)
        except Exception:
            pass
        raise
    try:
        # Structured output: log the validated object as JSON
        dump = getattr(result, "model_dump_json", None)
        log_agent_response(dump() if callable(dump) else str(result), success=True)
    except Exception:
        pass
    return result


def log_tool_execution(tool_name: str, parameters: dict = None, operation_num: int = None):
    """Log a tool execution.

    Args:
        tool_name: Name of the tool (e.g., 'run_shell', 'read_file')
        parameters: Optional dict of parameters passed to the tool
        operation_num: Optional operation number
    """
    entry = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "session_id": get_session_id(),
        "user": get_user_identity(),
        "event_type": "TOOL_EXECUTION",
        "tool_name": tool_name,
    }

    if parameters:
        # Truncate large parameter values (unless full logging is enabled)
        truncated_params = {}
        for key, value in parameters.items():
            if not config.AUDIT_LOG_FULL and isinstance(value, str) and len(value) > 200:
                truncated_params[key] = value[:200] + "... (truncated)"
            else:
                truncated_params[key] = value
        entry["parameters"] = truncated_params

    if operation_num is not None:
        entry["operation_num"] = operation_num

    _log_entry(entry)
