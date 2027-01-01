"""What a step's calculation came to, kept apart from whether the step ran.

A step can finish and save a refusal: it ran, and there is no estimate. The manual result card, the Agent's receipt,
the run's tables, the report draft and the completion check all read the outcome here, from the saved result itself or
from what the checkpoint recorded when the step stopped. Records saved before this module read the same way.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any

SHOWN_REASONS = 3


class Calculation(StrEnum):
    COMPUTED = "computed"
    PARTIAL = "partial"
    NOT_APPLICABLE = "not_applicable"
    REFUSED = "refused"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    PENDING = "pending"


WITHOUT_ESTIMATE = frozenset({Calculation.NOT_APPLICABLE, Calculation.REFUSED})
UNSUPPORTED = WITHOUT_ESTIMATE | {Calculation.PARTIAL}
_STOPPED = {"failed": Calculation.FAILED, "blocked": Calculation.BLOCKED, "cancelled": Calculation.CANCELLED}


def _rows(result: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    for holder in (result.get("result"), result):
        if isinstance(holder, Mapping) and isinstance(holder.get("results"), list):
            return [row for row in holder["results"] if isinstance(row, Mapping)]
    return [result]


def _joined(reasons: Iterable[str]) -> str:
    unique = list(dict.fromkeys(reasons))
    more = len(unique) - SHOWN_REASONS
    return " ".join([*unique[:SHOWN_REASONS], *([f"And {more} more reasons in the saved result."] if more > 0 else [])])


def result_calculation(result: Any) -> dict[str, Any]:
    """Read a saved result by the status its own rows declare."""
    rows = _rows(result) if isinstance(result, Mapping) else []
    refused = [row for row in rows if row.get("status") == "refused"]
    if not refused:
        return {"state": Calculation.COMPUTED.value}
    if len(refused) < len(rows):
        state = Calculation.PARTIAL
    elif all(row.get("incompatible_columns") for row in refused):
        state = Calculation.NOT_APPLICABLE
    else:
        state = Calculation.REFUSED
    offered = [row["alternatives"] for row in refused if isinstance(row.get("alternatives"), list)]
    return {"state": state.value, "reason": _joined(str(row["reason"]) for row in refused if row.get("reason")),
            "alternatives": list(dict.fromkeys(str(item) for items in offered for item in items))}


def recorded_calculation(result: Any) -> dict[str, Any] | None:
    """What a checkpoint keeps beside the product: nothing when the result was computed."""
    found = result_calculation(result)
    return None if found["state"] == Calculation.COMPUTED else found


def without_estimate(result: Any) -> bool:
    return result_calculation(result)["state"] in WITHOUT_ESTIMATE


def refused_failure(error: BaseException) -> dict[str, Any] | None:
    """The refusal behind a stopped step; None when what stopped it was technical."""
    from ..combinators.by_group import ByGroupRefusal
    from ..combinators.multiple_imputation import MultipleImputationRefusal
    from ..postestimation.core import PostestimationRefusal
    from ..research_contracts import NoEstimableResult
    from ..statistical_test_values import StatisticalTestContractError
    from .workflow import StepComputationFailed

    refusals = (ByGroupRefusal, MultipleImputationRefusal, PostestimationRefusal, StatisticalTestContractError)
    cause, seen = error, set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, NoEstimableResult):
            state = Calculation.NOT_APPLICABLE if cause.alternatives else Calculation.REFUSED
            return {"state": state.value, "reason": cause.reason, "alternatives": cause.alternatives}
        if isinstance(cause, refusals) or isinstance(cause, StepComputationFailed) and cause.refused:
            return {"state": Calculation.REFUSED.value, "reason": str(error)}
        cause = cause.__cause__
    return None


def step_calculation(step: Mapping[str, Any] | None, result: Any = None) -> dict[str, Any]:
    """The outcome of one recorded step, given its saved result when the caller holds it."""
    if step is None:
        return {"state": Calculation.PENDING.value}
    recorded = step.get("calculation")
    if isinstance(recorded, Mapping) and recorded.get("state") in set(Calculation):
        return dict(recorded)
    status = step.get("status")
    if status == "completed":
        return result_calculation(result)
    state = _STOPPED.get(status, Calculation.PENDING)
    return {"state": state.value, **({"reason": str(step["error"])} if step.get("error") else {})}


def record_calculations(record: Any) -> dict[str, dict[str, Any]]:
    """Every recorded step of one operation, by step id."""
    from ..repository.operation_records import workflow_step_states

    outputs = record.outputs if hasattr(record, "outputs") else record.get("outputs")
    outputs = outputs if isinstance(outputs, Mapping) else {}
    products = outputs.get("post_estimation_results")
    results = {item.get("workflow_step_id"): item.get("result") for item in products or () if isinstance(item, Mapping)}
    return {key: step_calculation(step, results.get(key))
            for key, step in workflow_step_states(outputs).items() if isinstance(step, Mapping)}


def overall(calculations: Iterable[Mapping[str, Any]]) -> str | None:
    """One state for a whole operation: mixed outcomes are partial, and a wait is no outcome yet."""
    states = [item["state"] for item in calculations]
    if not states or Calculation.PENDING in states:
        return None
    if set(states) == {Calculation.COMPUTED}:
        return Calculation.COMPUTED.value
    if Calculation.COMPUTED in states or Calculation.PARTIAL in states:
        return Calculation.PARTIAL.value
    for state in (Calculation.CANCELLED, Calculation.FAILED, Calculation.REFUSED, Calculation.NOT_APPLICABLE):
        if state in states:
            return state.value
    return Calculation.BLOCKED.value


def public_calculation(calculation: Mapping[str, Any]) -> dict[str, Any]:
    """The outcome with each alternative under the name the interface gives it."""
    from .operation_presentation import operation_title

    alternatives = calculation.get("alternatives")
    return {**calculation, **({"alternatives": [
        {"operation_id": item, "title": operation_title(item) or item} for item in alternatives]} if alternatives else {})}
