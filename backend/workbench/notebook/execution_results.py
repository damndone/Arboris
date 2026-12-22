"""Notebook execution evidence projection, without lifecycle mutation authority."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..services.pinned_run_directory import valid_project_run_id
from ..services.server_run_artifacts import RegisteredRunArtifacts


_TYPED_WORKFLOW_ERROR_CODE = re.compile(
    r"(?:^|[\s(])([A-Z][A-Z0-9_]{2,63}):"
)


def _bounded_workflow_error_code(*, status: str, error: object) -> str:
    """Return a stable error code without projecting arbitrary exception prose."""

    if status == "blocked":
        return "WORKFLOW_STEP_BLOCKED"
    if isinstance(error, str):
        match = _TYPED_WORKFLOW_ERROR_CODE.search(error)
        if match is not None:
            return match.group(1)
    return "WORKFLOW_STEP_FAILED"


@dataclass(frozen=True)
class ExecutionOutcome:
    """Execution and artifact validation are distinct. Only their joint success can advance the head."""

    option_id: str
    option_revision: int
    run_id: str | None
    execution_status: str
    artifact_validation: dict[str, Any]
    artifact_validation_scope: dict[str, Any]
    active_head_advanced: bool
    lifecycle_status: str

    @property
    def validation_status(self) -> str:
        return str(self.artifact_validation["validation_status"])

    def to_dict(self) -> dict[str, Any]:
        return {
            "option_id": self.option_id, "option_revision": self.option_revision, "run_id": self.run_id,
            "execution_status": self.execution_status, "artifact_validation": dict(self.artifact_validation),
            "artifact_validation_scope": dict(self.artifact_validation_scope),
            "active_head_advanced": self.active_head_advanced, "lifecycle_status": self.lifecycle_status,
        }


def trace_execution_result(trace, result, error_code):
    if trace is None:
        return
    identity = {name: result[name] for name in ("option_id", "option_revision")}
    status = result["execution_status"]
    payload = dict(identity, execution_status=status)
    if result["run_id"]:
        payload["run_id"] = result["run_id"]
    if error_code:
        payload["error_code"] = error_code
    trace.emit("option.execution.completed", payload=payload)
    validation = result["artifact_validation"]
    missing = [item["artifact_id"] for item in validation["issues"] if item["code"] == "ARTIFACT_REQUIRED_MISSING"]
    trace.emit("artifact_contract.validation.completed", payload={
        **identity, "validation_status": validation["validation_status"], "missing_required": missing,
        "checked_dimensions": list(validation["checked_dimensions"]),
        "artifact_validation_scope": result["artifact_validation_scope"],
    })
    if not result["committed"]:
        trace.emit("operation.error", payload={
            **identity, "code": error_code or "ARTIFACT_CONTRACT_UNSATISFIED", "fatal": False,
            "detail": f"execution_status={status}, validation_status={validation['validation_status']}",
        })


def workflow_execution_receipt(project_root: Path, workflow: Any, state: Any) -> dict[str, Any]:
    """Project only committed identities. Legacy checkpoints use the owning run snapshot."""
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS
    from ..services.pack_registry import p7_pack_registry
    from ..services.workflow_runtime_parts.projection import completed_branch_runs

    branches, failed, products = [], [], set()
    p7 = set(p7_pack_registry.operation_ids())
    steps = {step.step_id: step for step in workflow.steps}
    for key, result in sorted(state.steps.items()):
        step = steps.get(key)
        if step is None:
            raise ValueError(f"workflow state references undeclared step {key!r}")
        operation = step.operation_id
        if result.status in {"failed", "blocked"}:
            failed.append({"step_id": key, "operation_id": operation, "status": result.status,
                "error_code": _bounded_workflow_error_code(status=result.status, error=result.error)})
        elif result.status == "completed":
            declaration = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation)
            if declaration and declaration.produces_model_branches:
                branches.extend(completed_branch_runs(project_root, workflow, step, result))
            elif operation in p7 or operation.startswith("model."):
                products.update(result.artifact_ids)
    return {"workflow_id": workflow.workflow_id, "plan_fingerprint": workflow.plan_fingerprint,
            "status": state.status, "branch_runs": sorted(branches, key=lambda b: (b["branch_id"], b["run_id"])),
            "post_estimation_artifact_ids": sorted(products), "failed_steps": failed}


def workflow_produced_artifacts(root: Path, workflow, state, contract):
    """Read each referenced index once and verify the products used to accept this option."""
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    records, indexes, seen = [], {}, set()
    required = {item.artifact_id for item in contract.expected}
    steps = {step.step_id: WORKFLOW_STEP_SPEC_CONTRACTS[step.operation_id] for step in workflow.steps}
    for step_id, result in state.steps.items():
        if result.status != "completed":
            continue
        qualified = steps[step_id].produces_model_branches
        for ref in result.artifact_ids:
            run, key = ref.split(":", 1) if qualified else (workflow.target["run_id"], ref)
            if not valid_project_run_id(run) or not key:
                raise ValueError("Invalid workflow output reference")
            if (run, key) in seen:
                continue
            seen.add((run, key))
            if run not in indexes:
                indexes[run] = RegisteredRunArtifacts(root / "runs" / run), []
            index, checks = indexes[run]
            item = index.entry(key)
            if key in required or item["artifact_type"] == "p7_analysis":
                checks.append(item)
            records.append(item)
    for index, checks in indexes.values():
        index.verify_selection(checks)
    return records


def contract_artifact_projection(
    contract: Any, ambient_records: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Project ambient records by the current declaration-owned identities.

    Matching is intentionally by artifact identity only.  A record with a
    declared identity but the wrong type must remain in the validation view
    so the existing type guard can block the commit instead of being
    silently reclassified as missing.
    """

    expected = {item.artifact_id for item in contract.expected}
    return [dict(item) for item in ambient_records if item.get("artifact_id") in expected]


def artifact_validation_scope(
    mode: str, ambient_records: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Describe the validation input without reducing the ambient index."""

    ambient_artifact_ids = sorted(str(record.get("artifact_id")) for record in ambient_records)
    return {
        "mode": mode,
        "ambient_artifact_ids": ambient_artifact_ids,
        "ambient_artifact_count": len(ambient_artifact_ids),
    }
