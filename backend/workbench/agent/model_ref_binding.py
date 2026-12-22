"""Bind only unique conversational references after checking Workbench ownership."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def earlier_model_branches(project_root: Path, *, chain_id: str | None, session_id: str) -> dict[str, list[dict]]:
    """Model branches of this conversation's completed workflows by step id, the newest workflow's first."""

    from ..repository.operation_records import OperationRecordStore, completed_steps

    try:
        records = OperationRecordStore(Path(project_root) / "workbench", create=False).list_records()
    except (FileNotFoundError, OSError):
        return {}
    owned = sorted(
        (record for record in records
         if record.operation_id == "operation.multi_step"
         and record.agent_session_id == session_id and record.workflow_step_id is None
         and (not chain_id or record.chain_id == chain_id)),
        key=lambda record: (record.updated_at, record.record_id), reverse=True)
    branches: dict[str, list[dict]] = {}
    seen = set()
    for record in owned:
        steps = completed_steps(record)
        if not steps:
            continue
        declared = {step.get("step_id"): step.get("spec") or {} for step in (record.changes or {}).get("steps") or ()
                    if isinstance(step, Mapping) and isinstance(step.get("spec"), Mapping)}
        for step_id, state in steps.items():
            spec = declared.get(step_id) or {}
            specs = {branch.get("branch_id"): branch for branch in spec.get("branches") or ()
                     if isinstance(branch, Mapping)}
            fitted = [{**dict(branch), "spec": {"model_family": spec.get("model_family"), "source": spec.get("source"),
                                                **dict(specs.get(branch.get("branch_id")) or {})}}
                      for branch in (state or {}).get("model_branches") or ()
                      if isinstance(branch, Mapping) and branch.get("run_id") and branch.get("model_id")]
            if (state or {}).get("status") != "completed":
                continue
            for fit in fitted:
                key = (step_id, fit.get("branch_id"), fit["run_id"], fit["model_id"])
                if all(isinstance(part, str) and part for part in key) and key not in seen:
                    seen.add(key)
                    branches.setdefault(step_id, []).append(fit)
    return branches


def refuse_earlier_branch_readers(steps, earlier) -> None:
    """Offer the declared equivalent for a branch from a previous workflow."""
    from .tools import ToolVisibleError
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    local = {branch.get("branch_id") for step in steps if isinstance(step, dict)
             for branch in (step.get("spec") or {}).get("branches") or () if isinstance(branch, dict)}
    lines = []
    for step in steps:
        contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(step.get("operation_id")) if isinstance(step, dict) else None
        spec = step.get("spec") if isinstance(step, dict) else None
        if (contract is None or contract.reference_resolver_key != "workflow.model_branch"
                or not contract.completed_fit_alternative or not isinstance(spec, dict)
                or spec.get("branch_id") in local):
            continue
        if callable(earlier):
            earlier = earlier()
        named = [item for item in step.get("depends_on") or () if item in earlier]
        fits = [(producer, fit) for producer in (named or earlier) for fit in earlier[producer]
                if fit.get("branch_id") == spec.get("branch_id")]
        if len(fits) != 1:
            continue
        producer, fit = fits[0]
        replacement = _replacement_step(step, contract, fit)
        if replacement is None:
            continue
        complete = "model_ref" not in replacement["spec"]
        lines.append(f"step {step['step_id']}: branch {fit['branch_id']} was fitted by {producer} in an earlier "
                     f"workflow of this conversation (run {fit['run_id']}); {step['operation_id']} reads only a model "
                     "step of this workflow. "
                     + ("Send this step in its place: " + json.dumps(replacement, ensure_ascii=False) + "."
                        if complete else
                        f"Send {replacement['operation_id']} in its place with spec "
                        + json.dumps(replacement["spec"], ensure_ascii=False) + " and the fields its contract adds "
                        f"(inspect_operation_contract, step_operation_ids [{replacement['operation_id']}])."))
    if lines:
        raise ToolVisibleError("EARLIER_FIT_BRANCH: " + " ".join(lines) + " Nothing ran.")


def _replacement_step(step: Mapping[str, Any], contract, fit: Mapping[str, Any]) -> dict | None:
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    alternative = str(contract.completed_fit_alternative).split()[0]
    target = WORKFLOW_STEP_SPEC_CONTRACTS.get(alternative)
    spec = fit.get("spec") or {}
    if target is None or not contract.accepts_model_family(spec.get("model_family")):
        return None
    if target.model_reference_fields:
        return {"step_id": step["step_id"], "operation_id": alternative, "depends_on": [],
                "spec": {"model_ref": "model:" + fit["model_id"], "model_run_id": fit["run_id"]}}
    roles = (((target.field_schemas or {}).get("column_bindings") or {}).get("properties")) or {}
    single = [role for role, kind in roles.items() if kind.get("type") == "string"]
    many = [role for role, kind in roles.items() if kind.get("type") == "array"]
    if (len(single) > 1 or len(many) > 1 or not roles or spec.get("source") or spec.get("categorical")
            or spec.get("polynomials") or not spec.get("outcome") or not isinstance(spec.get("predictors"), list)):
        return None
    bindings = {**({single[0]: spec["outcome"]} if single else {}),
                **({many[0]: list(spec["predictors"])} if many else {})}
    return {"step_id": step["step_id"], "operation_id": alternative, "depends_on": [],
            "spec": {"input_mode": "typed", "column_bindings": bindings, "options": {}}}


def _unique_fit(candidates, index, field, run_field, spec):
    from ..refusals import refuse
    from .tools import ToolVisibleError

    identities = dict.fromkeys((fit["run_id"], fit["model_id"]) for fit in candidates)
    if len(identities) > 1:
        raise refuse(ToolVisibleError,
                     "MODEL_REFERENCE_AMBIGUOUS: several completed fits match. Select the saved run and model "
                     "and keep only local step IDs in depends_on.",
                     field=f"changes.steps[{index}].spec",
                     choices=[{**spec, field: "model:" + model, run_field: run} for run, model in identities])
    return next(iter(identities), None)


def bind_model_references(steps: list[Any], *, project_root: Path | None, target_run_id: str | None,
                          earlier) -> list[Any]:
    """Return the steps with each model reference only one fit can mean bound to that fit."""

    from ..contracts.common.errors import WorkflowExecutionError
    from ..postestimation.workflow_steps import model_reference_in_scope
    from ..research_specifications import model_id_from_ref, model_step_reference
    from .tools import tool_note
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    by_id = {step["step_id"]: step for step in steps if isinstance(step, dict) and isinstance(step.get("step_id"), str)}
    bound_steps = []
    for index, step in enumerate(steps):
        contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(step.get("operation_id")) if isinstance(step, dict) else None
        spec = step.get("spec") if isinstance(step, dict) else None
        if contract is None or not contract.model_reference_fields or not isinstance(spec, dict):
            bound_steps.append(step)
            continue
        spec, depends_on = dict(spec), list(step.get("depends_on") or [])
        for field in contract.model_reference_fields:
            run_field = field.replace("_ref", "_run_id")
            if field not in spec or run_field in spec:
                continue
            try:
                plan_local = model_step_reference(spec[field])
                if plan_local:
                    producer, branch_id = plan_local
                    if producer in by_id:
                        continue
                else:
                    model_id = model_id_from_ref(spec[field])
                    if not project_root or not target_run_id:
                        continue
                    ref = model_reference_in_scope(project_root, target_run_id, model_id,
                        (by_id[key] for key in depends_on if key in by_id), WORKFLOW_STEP_SPEC_CONTRACTS)
                    if ref is not None:
                        if ref != model_id:
                            spec[field] = ref
                            tool_note(f"step {step['step_id']}: {field} is bound to {ref}, the declared {model_id} producer.")
                        continue
            except WorkflowExecutionError:
                continue
            if callable(earlier):
                earlier = earlier()
            if plan_local:
                fits = [branch for branch in earlier.get(producer, ()) if branch.get("branch_id") == branch_id]
                fit = _unique_fit(fits, index, field, run_field, spec)
                if fit is None:
                    continue
                run, model = fit
                spec[field], spec[run_field] = "model:" + model, run
                depends_on = [item for item in depends_on if item != producer]
                tool_note(f"step {step['step_id']}: {producer} is a step of an earlier workflow of this conversation; "
                          f"{field} is bound to its fit {model} in run {run}.")
                continue
            named = [item for item in depends_on if item not in by_id and item in earlier]
            pool = [(item, branch) for item in (named or earlier) for branch in earlier[item]
                    if branch.get("model_id") == model_id]
            fit = _unique_fit((branch for _, branch in pool), index, field, run_field, spec)
            if fit is None:
                continue
            spec[run_field] = fit[0]
            matched = {item for item, _ in pool if item in named}
            depends_on = [item for item in depends_on if item not in matched]
            tool_note(f"step {step['step_id']}: run {target_run_id} has no saved {model_id}; this conversation fitted "
                      f"it in run {fit[0]}, so {run_field} is bound to that run.")
        bound_steps.append({**step, "spec": spec, "depends_on": depends_on})
    return bound_steps
