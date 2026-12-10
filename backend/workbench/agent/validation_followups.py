"""What a refused workflow can be told from this session's own record, beyond the bare validation message.

Panels qr55-ask-7e702656, d011a69d and 6380e031 (2026-12-09/10): nine refusals named a step the model had put in
its previous proposal, sent seconds earlier and not yet run. The validator sees one request; the session holds
the proposal that defines the step, so the follow-up says which proposal holds it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Any

MAX_STEP_TEXT = 700
_UNKNOWN_STEPS = (re.compile(r"depends on unknown step\(s\): (.+?)\. depends_on names"),
                  re.compile(r"source refers to unknown step: (\S+)"))
_NOT_RUN = {"pending", "awaiting_confirmation", "prepared", "plan_pending"}


def unknown_step_ids(message: str) -> list[str]:
    for pattern in _UNKNOWN_STEPS:
        if match := pattern.search(message):
            return [part.strip() for part in match.group(1).split(",") if part.strip() and "…" not in part]
    return []


def earlier_step_note(message: str, revisions: Sequence[Any], status_of: Callable[[str], str]) -> str | None:
    """Name the session proposal that defines each unknown step, newest first, and how to use it here."""

    notes = []
    for step_id in unknown_step_ids(message):
        for revision in reversed(revisions):
            step = _step(revision, step_id)
            if step is None:
                continue
            status = status_of(revision.proposal_id)
            if status in _NOT_RUN:
                shown = json.dumps(step, ensure_ascii=False, sort_keys=True, default=str)
                notes.append(
                    f"Step {step_id} is in your proposal {revision.proposal_id}, which has not run, so this request "
                    f"cannot read it. Send one request whose changes.steps holds step {step_id} and this step"
                    + (f"; step {step_id} as you sent it: {shown}" if len(shown) <= MAX_STEP_TEXT else "")
                    + ".")
            else:
                notes.append(
                    f"Step {step_id} belongs to your proposal {revision.proposal_id} ({status}), not to this request. "
                    "If it ran, read its output with inspect_completed_operations and target that node; otherwise "
                    f"send step {step_id} again in this changes.steps.")
            break
    return " ".join(notes) or None


def without_completed_dependencies(arguments: dict[str, Any], completed: Callable[[], set[str]]) -> dict[str, Any]:
    """depends_on entries naming steps this conversation already ran to completion are met, so they are removed.

    2,119 live runs: about 60 requests were refused because depends_on named a step of an earlier request
    (describe, did_model, cox) that had run; ordering after it is already true. A step that has not run, or one
    a step reads through source, is left for validation to refuse with the proposal that holds it.
    """
    from .tools import tool_note

    changes = arguments.get("changes")
    steps = changes.get("steps") if isinstance(changes, dict) else None
    if arguments.get("operation_id") != "operation.multi_step" or not isinstance(steps, list):
        return arguments
    own = {step.get("step_id") for step in steps if isinstance(step, dict)}
    finished: set[str] | None = None
    rewritten = []
    for step in steps:
        depends = step.get("depends_on") if isinstance(step, dict) else None
        earlier = [item for item in depends or () if isinstance(item, str) and item not in own]
        source = (step.get("spec") or {}).get("source") if isinstance(step, dict) else None
        read = source.get("from_step") if isinstance(source, dict) else None
        if not earlier or read in earlier:
            rewritten.append(step)
            continue
        finished = completed() if finished is None else finished
        if not set(earlier) <= finished:
            rewritten.append(step)
            continue
        rewritten.append({**step, "depends_on": [item for item in depends if item not in earlier]})
        tool_note(f"step {step.get('step_id')}: {', '.join(earlier)} already ran in this conversation, so the order "
                  "is met; removed from depends_on. Its results are read with inspect_operation_artifact.")
    return {**arguments, "changes": {**changes, "steps": rewritten}}


def _step(revision: Any, step_id: str) -> dict[str, Any] | None:
    changes = getattr(revision, "changes", None)
    steps = changes.get("steps") if isinstance(changes, dict) else None
    for step in steps or ():
        if isinstance(step, dict) and step.get("step_id") == step_id:
            return step
    return None
