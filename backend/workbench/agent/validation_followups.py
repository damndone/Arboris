"""What a refused workflow can be told from this session's own record, beyond the bare validation message.

Panels qr55-ask-7e702656, d011a69d and 6380e031 (2026-12-09/10): nine refusals named a step the model had put in
its previous proposal, sent seconds earlier and not yet run, and seven sent data.subset with filters but no
columns. The validator sees one request; the session holds the proposal that defines the step and the table the
subset reads, so the follow-up says which proposal holds the step and lists the columns to keep.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any

MAX_STEP_TEXT = 700
MAX_LISTED_COLUMNS = 60
_UNKNOWN_STEPS = (re.compile(r"depends on unknown step\(s\): (.+?)\. depends_on names"),
                  re.compile(r"source refers to unknown step: (\S+)"))
_SUBSET_WITHOUT_COLUMNS = re.compile(r"data\.subset spec is missing required field\(s\): columns")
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


def subset_columns_note(message: str, arguments: dict[str, Any], columns: Iterable[str] | None) -> str | None:
    """A subset that filters rows and names no columns is told every column of the table it reads."""

    if not _SUBSET_WITHOUT_COLUMNS.search(message) or columns is None:
        return None
    steps = (arguments.get("changes") or {}).get("steps") if isinstance(arguments.get("changes"), dict) else None
    subsets = [step for step in steps or () if isinstance(step, dict) and step.get("operation_id") == "data.subset"
               and isinstance(step.get("spec"), dict) and "columns" not in step["spec"]]
    if len(subsets) != 1 or "source" in subsets[0]["spec"]:
        return None
    names = [str(column) for column in columns]
    if not names or len(names) > MAX_LISTED_COLUMNS:
        return None
    return ("data.subset keeps only the columns it names. To keep every column of the target table, set columns to "
            + json.dumps(names, ensure_ascii=False) + "; leave out any the later steps do not need.")


def _step(revision: Any, step_id: str) -> dict[str, Any] | None:
    changes = getattr(revision, "changes", None)
    steps = changes.get("steps") if isinstance(changes, dict) else None
    for step in steps or ():
        if isinstance(step, dict) and step.get("step_id") == step_id:
            return step
    return None
