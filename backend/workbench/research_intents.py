"""Declared role bindings over Workbench operations, shared by local and assisted clients."""
from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass
from typing import Callable

from jsonschema import Draft202012Validator

from .contracts.common.errors import OperationValidationError
from .data_v2 import all_zero_one, bounded_distinct_count


@dataclass(frozen=True)
class Design:
    title: str
    fields: dict
    build: Callable
    optional: tuple = ()
    results: Callable | None = None

    def schema(self, name):
        return {"type": "object", "additionalProperties": False,
                "properties": {"design": {"const": name}, **self.fields},
                "required": ["design", *(key for key in self.fields if key not in self.optional)]}


def _column(title):
    return {"title": title, "type": "string", "minLength": 1, "x-column": True}


def _level(title):
    return {"title": title, "anyOf": [{"type": "string", "minLength": 1}, {"type": "number"}]}


def _design(intent):
    return {"id": "two_group_two_period", "outcome": intent["outcome"], "group": intent["group"],
            "period": intent["time"], "control": intent.get("control_group"), "treated": intent["treated_group"],
            "pre": intent.get("pre_period"), "post": intent["post_period"]}


def _difference(intent, target, frame):
    from .agent.playbook_chains import two_period_steps
    from .config import WorkbenchConfig

    design = _design(intent)
    steps, limits = two_period_steps(design, frame, minimum_fit_n=WorkbenchConfig().min_model_n)
    intent.update(control_group=design["control"], pre_period=design["pre"])
    limits.append("Two periods cannot verify parallel trends or rule out group-specific shocks. "
                  "Unadjusted OLS standard errors assume independent, homoskedastic errors.")
    return steps, limits


def _means(intent, target, frame):
    import pandas as pd

    outcome, group = intent["outcome"], intent["group"]
    if not pd.api.types.is_numeric_dtype(frame[outcome]) or pd.api.types.is_bool_dtype(frame[outcome]):
        raise OperationValidationError("Select a numeric outcome for the mean comparison.")
    if bounded_distinct_count(frame[group][frame[outcome].notna()], limit=3) != 2:
        raise OperationValidationError("Select a group with two observed levels.")
    return [{"step_id": "comparison", "operation_id": "test.t_tests", "spec": {
        "input_mode": "frame", "column_bindings": {"columns": [outcome, group]}, "options": {}}}], [
        "Independent groups. A difference in means alone does not establish causality."]


def _first_stage(intent, target, frame):
    return [{"step_id": "stage", "operation_id": "iv.first_stage", "spec": {
        "model_ref": intent["model_ref"], "model_run_id": target["run_id"]}}], [
        "First-stage strength cannot establish instrument exogeneity or the exclusion restriction."]


def _binary(intent, target, frame):
    from .agent.playbook_chains import expand_workflow_playbook

    playbook = {"id": "binary_response", "outcome": intent["outcome"], "predictors": intent["predictors"]}
    observed = frame[intent["outcome"]].dropna()
    binary = all_zero_one(observed.to_numpy(copy=False)) if observed.dtype == "float64" else observed.isin([0, 1]).all()
    if not binary or bounded_distinct_count(observed, limit=2) != 2:
        raise OperationValidationError("Select a binary outcome coded 0 and 1.")
    return expand_workflow_playbook({"changes": {"playbook": playbook}})["changes"]["steps"], [
        "Compare effects on the probability scale. Link coefficients use different scales."]


def _did_results(root, record, intent):
    from .agent.completion_fit_receipt import two_period_results

    return two_period_results(root, record, _design(intent))


_DESIGNS = {
    "difference_in_differences": Design("Difference in differences", {
        "outcome": _column("Outcome"), "group": _column("Group"), "time": _column("Time"),
        "treated_group": _level("Treated group"), "post_period": _level("Post period"),
        "control_group": _level("Control group"), "pre_period": _level("Pre period")},
        _difference, ("control_group", "pre_period"), _did_results),
    "compare_means": Design("Compare group means", {"outcome": _column("Outcome"), "group": _column("Group")}, _means),
    "iv_first_stage": Design("Inspect IV first stage", {
        "model_ref": {"type": "string", "pattern": "^model:[^/\\\\]+$", "title": "IV model", "x-model": True}}, _first_stage),
    "compare_binary_specs": Design("Compare binary response models", {
        "outcome": _column("Outcome"), "predictors": {"type": "array", "items": _column("Predictor"),
        "title": "Predictors", "minItems": 1, "uniqueItems": True, "x-column": True}}, _binary),
}


def catalog():
    return [{"id": name, "title": spec.title, "schema": deepcopy(spec.schema(name))} for name, spec in _DESIGNS.items()]


def intent_signatures():
    """List every accepted role from the same declarations as the manual form and MCP."""
    return ", ".join(
        name + "(" + ",".join(role + ("?" if role in design.optional else "")
                              for role in design.fields) + ")"
        for name, design in _DESIGNS.items()
    )


def compile_intent(intent, target, frame):
    name = intent.get("design") if isinstance(intent, dict) else None
    if not isinstance(name, str) or name not in _DESIGNS:
        raise OperationValidationError("Choose a declared research design.")
    spec = _DESIGNS[name]
    error = next(Draft202012Validator(spec.schema(name)).iter_errors(intent), None)
    if error:
        raise OperationValidationError(f"{error.json_path}: {error.message}")
    columns = []
    for key, field in spec.fields.items():
        value = intent.get(key)
        if field.get("x-column"):
            columns.extend(value if isinstance(value, list) else [value])
        if isinstance(value, float) and not math.isfinite(value):
            raise OperationValidationError(f"Select a finite level for {key}.")
    if len(set(columns)) != len(columns) or any(col not in frame for col in columns):
        raise OperationValidationError("Bind each role to a distinct existing column.")
    resolved = deepcopy(intent)
    steps, limits = spec.build(resolved, target, frame)
    return steps, {"intent": resolved, "assumptions": limits}, {col: str(frame[col].dtype) for col in columns}


def summary(root, research, record, *, for_agent=False):
    result = deepcopy(research)
    project = _DESIGNS[result["intent"]["design"]].results
    if project and record and record.status == "completed":
        try:
            rows, minimum, fitted = project(root, record, result["intent"])
            result["results"] = rows
            if for_agent:
                result.update(columns=list(record.preconditions["design_column_types"]),
                              minimum_cell_size=minimum, includes_model=fitted)
        except (KeyError, IndexError, TypeError, ValueError, OSError, ArithmeticError):
            result["assumptions"].append("Research results unavailable. Check the registered source and step artifacts.")
    return result


def preview(project_root, target, intent, request_id):
    from .services.manual_operations import run_manual_operation

    return run_manual_operation(project_root, {"request_id": request_id, "target": target,
                                               "intent": intent, "mode": "preview"})


def lookup(project_root, request_id):
    from .services.manual_operations import research_preview

    return research_preview(project_root, request_id)


def bind_workflow(arguments, intent, root):
    from .agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS, validate_workflow_steps
    from .statistical_exploration import resolve_statistical_source

    if intent is None:
        if set(arguments["changes"]) != {"playbook"}:
            raise OperationValidationError("Select one registered two-period playbook.")
        design = arguments["changes"]["playbook"]
        intent = {"design": "difference_in_differences", "outcome": design["outcome"], "group": design["group"],
                  "time": design["period"], "treated_group": design["treated"], "post_period": design["post"],
                  "control_group": design["control"], "pre_period": design["pre"]}
    target = arguments["target"]
    context, frame = resolve_statistical_source(root, source_run_id=target["run_id"], source_node_id=target["node_ref"],
                                                source_artifact_id=target["artifact_id"])
    if context["source_sha256"] != arguments["preconditions"]["source_artifact_fingerprint"]:
        raise OperationValidationError("The selected dataset changed. Inspect the current source.")
    steps, research, types = compile_intent(intent, target, frame)
    validate_workflow_steps(steps, available_columns=list(frame.columns))
    return {**arguments, "changes": {"steps": steps},
            "preconditions": {**arguments["preconditions"], "research": research, "design_column_types": types},
            "expected_effect": arguments.get("expected_effect") or [WORKFLOW_STEP_SPEC_CONTRACTS[step["operation_id"]].summary for step in steps],
            "risks": [*arguments.get("risks", []), *research["assumptions"]]}, context["source_sha256"]
