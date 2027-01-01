"""The delivery check behind a final reply, carried into the history the model reads.

The person sees the check beneath the reply; the model saw only its reply with the completion marker replaced, and
repeated the same summary after each nudge without learning what was missing. The check is the Workbench's message,
not part of the reply: written into the reply, it taught the model to end its own replies with one.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .bounds import listed

MAX_MISSING = 12
MAX_NEXT_STEP = 600
NOTE_NAME = "workbench_delivery_check"


def delivery_gap(message: Mapping[str, Any], payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """The message that follows ``message`` in the history, when its delivery check found something missing."""
    check = payload.get("completion_check")
    if (message.get("role") != "assistant" or payload.get("tool_calls") or not isinstance(check, Mapping)
            or check.get("status") != "partial" or not check.get("missing") or check.get("execution_held")
            or not isinstance(message.get("content"), str) or message["content"] != payload.get("content")):
        return None
    note = "Workbench delivery check after the previous reply: partial. Missing: " + listed(check["missing"], MAX_MISSING) + "."
    next_step = check.get("next_step")
    if isinstance(next_step, str) and next_step.strip():
        note += " Next step: " + next_step.strip()[:MAX_NEXT_STEP]
    note += " Do not claim completion before the check passes; if a requirement cannot be met, state it as the remaining gap."
    return {"role": "system", "name": NOTE_NAME, "content": note}
