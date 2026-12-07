"""The delivery check behind a reply that claimed completion, carried into the model's own history.

The person sees the check beneath the reply; the model saw only its reply with the completion marker replaced, and
repeated the same summary after each nudge without learning what was missing.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

MAX_MISSING = 12
MAX_NEXT_STEP = 600


def with_delivery_gap(message: dict[str, Any], payload: Mapping[str, Any]) -> dict[str, Any]:
    check = payload.get("completion_check")
    if (message.get("role") != "assistant" or payload.get("tool_calls") or not isinstance(check, Mapping)
            or check.get("status") != "partial" or not check.get("missing")
            or not isinstance(message.get("content"), str) or message["content"] != payload.get("content")):
        return message
    from .completion import claims_completion
    if not claims_completion(message["content"]):
        return message
    missing = [str(code) for code in check["missing"][:MAX_MISSING]]
    note = "Workbench delivery check after this reply: partial. Missing: " + ", ".join(missing) + "."
    next_step = check.get("next_step")
    if isinstance(next_step, str) and next_step.strip():
        note += " Next step: " + next_step.strip()[:MAX_NEXT_STEP]
    note += " Do not claim completion before the check passes; if a requirement cannot be met, state it as the remaining gap."
    return {**message, "content": message["content"] + "\n\n[" + note + "]"}
