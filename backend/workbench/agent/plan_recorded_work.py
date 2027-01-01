"""Count finished work for a plan that is written down after it.

Without a plan each fit is confirmed on its own card. The steps of a plan saved afterwards are done because verified
operations of the conversation are on record for them, not because the model says so.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ..repository.plans import PlanStep, remaining_operations
from .plan_criteria import _published, _validated_record


def _bound(evidence: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [ref for refs in evidence.values() if isinstance(refs, list) for ref in refs
            if isinstance(ref, dict) and {"run_id", "artifact_id"} <= ref.keys()]


@dataclass(frozen=True)
class _Work:
    """One completed workflow step on record."""

    step_id: str
    operation_id: str
    named: bool
    same_source: bool


def _recorded(root: Path, session_id: str, refs: Sequence[Mapping[str, Any]],
              source: Mapping[str, Any] | None) -> Iterator[_Work]:
    """The verified, completed workflow steps of this conversation: whether a bound result shows one, and on which data."""
    from ..analysis_ledger import read
    from ..services.research_history import proposal_matches_plan_source

    seen = set()
    for row in read(root):
        record_id = row.get("record_id")
        if (row.get("session_id") != session_id or row.get("source") != "operation.multi_step"
                or row.get("status") != "completed" or not record_id or record_id in seen):
            continue
        seen.add(record_id)
        try:
            record, workflow, _ = _validated_record(root, record_id)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        same_source = source is None or proposal_matches_plan_source(root, record, source)
        for item in record.changes["steps"]:
            state = workflow["steps"].get(item["step_id"]) or {}
            if state.get("status") == "completed" and not state.get("error"):
                yield _Work(item["step_id"], item["operation_id"],
                            any(_published(record, state, ref) for ref in refs), same_source)


def count_recorded_work(root: Path, session_id: str, steps: tuple[PlanStep, ...], evidence: Mapping[str, Any] | None,
                        source: Mapping[str, Any] | None = None) -> tuple[PlanStep, ...]:
    """Cover the steps called done whose work is on record; a claim that no record shows stays uncovered.

    A completed workflow step with the plan step's id and operation is that step. The other claims count together or not
    at all: when the bound results show their work, or, if no claim was found by id, when this conversation holds exactly
    that much work of those kinds beyond what its other steps already count, so nothing is left to choose.
    """
    claimed = [step for step in steps if step.status == "done" and step.proposal_ref is None and remaining_operations(step)]
    if not claimed:
        return steps
    work = list(_recorded(Path(root), session_id, _bound(evidence or {}), source))
    ran = {step.step_id: Counter(item.operation_id for item in work if item.same_source and item.step_id == step.step_id)
           for step in claimed}
    found = {step.step_id for step in claimed if remaining_operations(step) <= ran[step.step_id]}
    others = [step for step in claimed if step.step_id not in found]
    needed = sum((remaining_operations(step) for step in others), Counter())
    spare = [item for item in work if item.step_id not in found]
    shown = Counter(item.operation_id for item in spare if item.named)
    held = Counter(item.operation_id for item in spare if item.same_source)
    taken = Counter(op for step in steps if step not in claimed for op in step.completed_operation_ids)
    if needed <= shown or not found and all(held[op] == count + taken[op] for op, count in needed.items()):
        found |= {step.step_id for step in others}
    return tuple(replace(step, completed_operation_ids=step.operation_ids) if step in claimed and step.step_id in found
                 else step for step in steps)
