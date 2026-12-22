"""What a refusal offers the Agent besides its reason: one next action the server states as data.

A refusal names its reason in the message. When the server already holds what the Agent needs to
proceed, the refusal also carries exactly one of: arguments to resend as given (``corrected_arguments``
or ``corrected_changes``), a server-built request (``request_ref``), the one read that answers it
(``next_call``: a tool_id and its arguments), the values to choose from (``choices`` for one ``field``),
or, for a protection, what the Agent must ``decide``.
"""

from __future__ import annotations

import json
from typing import Any

FIXES = ("corrected_arguments", "corrected_changes", "request_ref", "next_call", "choices", "decide")
MAX_CHOICES = 16
_ACTIONS = (("corrected_arguments", "resend"), ("corrected_changes", "resend"), ("keep_steps", "resend"),
            ("request_ref", "resend"), ("next_call", "call"), ("choices", "choose"), ("decide", "decide"),
            ("example_arguments_patch", "patch"))


def refuse(error_type: type[BaseException], message: str, *, field: str | None = None, **fix: Any) -> BaseException:
    """The exception to raise, carrying exactly one next action."""
    return with_fix(error_type(message), field=field, **fix)


def with_fix(error: BaseException, *, field: str | None = None, **fix: Any) -> BaseException:
    """Attach exactly one next action to a refusal built elsewhere, and return it to raise."""
    offered = {key: value for key, value in fix.items() if value is not None}
    if len(offered) != 1 or next(iter(offered)) not in FIXES:
        raise TypeError(f"a refusal offers exactly one of {', '.join(FIXES)}; given {sorted(offered)}")
    if "next_call" in offered and set(offered["next_call"]) != {"tool_id", "arguments"}:
        raise TypeError("next_call names a tool_id and its arguments")
    if "choices" in offered:
        if not field or not offered["choices"]:
            raise TypeError("choices name the field they fill and offer at least one value")
        unique = list({json.dumps(value, sort_keys=True, default=str): value for value in offered["choices"]}.values())
        shown, omitted = unique[:MAX_CHOICES], max(0, len(unique) - MAX_CHOICES)
        offered = {"choices": shown, **({"choices_omitted": omitted} if omitted else {})}
    error.refusal_fix = {**({"field": field} if field else {}), **offered}
    return error


def refusal_fix(error: BaseException | None) -> dict[str, Any]:
    """The action attached to this refusal or to the refusal it re-raises."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        fix = getattr(error, "refusal_fix", None)
        if isinstance(fix, dict):
            return dict(fix)
        error = error.__cause__ or error.__context__
    return {}


def refusal_action(detail: dict[str, Any]) -> str:
    """The kind of next action a refusal detail offers: resend, choose, decide, patch, or text only."""
    return next((action for key, action in _ACTIONS if key in detail), "text")
