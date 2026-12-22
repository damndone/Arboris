"""Summaries: bounded read-only context projection. (operations)."""

from __future__ import annotations

from typing import Any
from ..bounds import head
from ...repository.operation_records import OperationRecord, operation_artifact_ids, workflow_step_states
from ..operation_outcome import produced_run
from .requests import _PROJECT_RUN_ID_RE


def _bounded_artifact_manifest(
    manifest: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    allowed = (
        "expected",
        "available",
        "readable",
        "artifact_id",
        "filename",
        "schema_valid",
        "model_id",
        "available_count",
        "legacy_debug_only",
    )
    bounded: dict[str, dict[str, Any]] = {}
    for section, value in manifest.items():
        if not isinstance(section, str) or not isinstance(value, dict):
            continue
        bounded[section] = {key: value[key] for key in allowed if key in value}
    return bounded


def _operation_model_branch_view(step: dict[str, Any]) -> tuple[list[dict[str, str]], int]:
    """The first 16 of a step's model branches as durable ids, and how many more it has."""

    branches = step.get("model_branches")
    return head((
        {key: branch[key] if isinstance(branch[key], str) and len(branch[key]) <= 300 else ""
         for key in ("branch_id", "run_id", "model_id") if key in branch}
        for branch in (branches if isinstance(branches, list) else [])
        if isinstance(branch, dict) and isinstance(branch.get("run_id"), str)
        and _PROJECT_RUN_ID_RE.fullmatch(branch["run_id"])
        and step.get("status") == "completed"
    ), 16)


def produced_run_reader(run_id: str) -> dict[str, Any]:
    """The exact read for an operation whose result is a new run rather than artifacts of this node."""
    return {"tool_id": "read_reports", "arguments": {"run_id": run_id}}


def _bounded_completed_operation(record: OperationRecord) -> dict[str, Any]:
    workflow_state = record.outputs.get("workflow_state") or {}
    steps = workflow_step_states(record.outputs)
    workflow_steps: list[dict[str, Any]] = []
    for step_id, step in sorted(steps.items()):
        if not isinstance(step_id, str) or not isinstance(step, dict):
            continue
        artifact_ids = step.get("artifact_ids")
        row_counts = step.get("row_counts")
        model_branches, branches_omitted = _operation_model_branch_view(step)
        step_artifacts, artifacts_omitted = head((
            item for item in (artifact_ids if isinstance(artifact_ids, list) else [])
            if isinstance(item, str) and item), 16)
        workflow_steps.append(
            {
                "step_id": step_id,
                "status": str(step.get("status") or "unknown"),
                "artifact_ids": step_artifacts,
                **({"artifact_ids_omitted": artifacts_omitted} if artifacts_omitted else {}),
                **({"model_branches": model_branches} if model_branches else {}),
                **({"model_branches_omitted": branches_omitted} if branches_omitted else {}),
                "row_counts": {
                    str(key): value
                    for key, value in (row_counts.items() if isinstance(row_counts, dict) else ())
                    if isinstance(value, int) and not isinstance(value, bool)
                },
            }
        )
    produced = produced_run(record.to_dict())
    artifact_ids, artifacts_omitted = head(operation_artifact_ids(record), 16)
    steps_shown, steps_omitted = head(workflow_steps, 16)
    return {
        "operation_record_id": record.record_id,
        "operation_id": record.operation_id,
        "operation_version": record.operation_version,
        "status": record.status,
        "artifact_ids": artifact_ids,
        **({"artifact_ids_omitted": artifacts_omitted} if artifacts_omitted else {}),
        **({"produced_run_id": produced, "read_result_with": produced_run_reader(produced)} if produced else {}),
        "workflow": {
            **{key: workflow_state.get(key) if isinstance(workflow_state, dict) and isinstance(workflow_state.get(key), str) else None
               for key in ("workflow_id", "status")},
            "steps": steps_shown,
            **({"steps_omitted": steps_omitted} if steps_omitted else {}),
        },
    }
