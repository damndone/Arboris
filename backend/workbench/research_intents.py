"""Declared role bindings over Workbench operations, shared by local and assisted clients."""
from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass
from types import MappingProxyType
from typing import Callable

from .config import WorkbenchConfig
from .contracts.common.errors import OperationValidationError
from .data_v2 import all_zero_one, bounded_distinct_count, numeric_traits


@dataclass(frozen=True)
class Design:
    title: str
    fields: dict
    build: Callable
    checks: str
    required_operations: tuple[str, ...]
    optional: tuple = ()
    results: Callable | None = None
    descriptive_below: int = 0
    minimum_rows: int = 0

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

    design = _design(intent)
    steps, limits = two_period_steps(design, frame, minimum_fit_n=WorkbenchConfig().min_model_n)
    intent.update(control_group=design["control"], pre_period=design["pre"])
    limits.append("Two periods cannot verify parallel trends or rule out group-specific shocks. "
                  "Unadjusted OLS standard errors assume independent, homoskedastic errors.")
    return steps, limits


def _means(intent, target, frame):
    from .statistical_tests import check_welch_columns

    outcome, group = intent["outcome"], intent["group"]
    try:
        check_welch_columns(frame, outcome, group)
    except ValueError as exc:
        raise OperationValidationError(str(exc)) from exc
    return [_comparison_step(outcome, group)], [
        "Independent groups. A difference in means alone does not establish causality.",
        "One two-sided Welch test using rows with observed outcome and group. "
        "Benjamini-Hochberg correction covers this comparison only."]


def _comparison_step(outcome, group):
    return {"step_id": "comparison", "operation_id": "test.t_tests", "spec": {
        "input_mode": "frame", "column_bindings": {"columns": [outcome, group]},
        "options": {"group_column": group}}}


def _first_stage(intent, target, frame):
    return [{"step_id": "stage", "operation_id": "iv.first_stage", "spec": {
        "model_ref": intent["model_ref"], "model_run_id": target["run_id"]}}], [
        "First-stage strength cannot establish instrument exogeneity or the exclusion restriction."]


def _binary(intent, target, frame):
    from .agent.playbook_chains import expand_workflow_playbook

    playbook = {"id": "binary_response", "outcome": intent["outcome"], "predictors": intent["predictors"]}
    outcome = frame[intent["outcome"]]
    traits = numeric_traits(outcome)
    if traits is None:
        observed = outcome.dropna()
        valid = all_zero_one(observed.to_numpy(copy=False)) if observed.dtype == "float64" else observed.isin([0, 1]).all()
        binary = valid and bounded_distinct_count(observed, limit=2) == 2
    else:
        binary = traits.binary
    if not binary:
        raise OperationValidationError("Select a binary outcome coded 0 and 1.")
    return expand_workflow_playbook({"changes": {"playbook": playbook}})["changes"]["steps"], [
        "Compare effects on the probability scale. Link coefficients use different scales."]


def _did_results(root, record, intent):
    from .agent.completion_fit_receipt import two_period_results

    return two_period_results(root, record, _design(intent))


def _mean_results(root, record, intent):
    from .agent.completion_fit_receipt import single_capability_result

    outcome, group = intent["outcome"], intent["group"]
    result, ref = single_capability_result(root, record, _comparison_step(outcome, group))
    row, = result["result"]["results"]
    first, second = row["groups"]
    counts = row["group_sizes"]
    if (set(record.preconditions["design_column_types"]) != {outcome, group}
            or result["source_columns"] != [outcome, group] or result["correction_scope"] != "named:t_tests"
            or row["test_type"] != "welch_t_test" or row["outcome"] != outcome or row["group"] != group
            or not all(isinstance(v, str) for v in (first, second)) or first == second
            or len(counts) != 2 or any(type(n) is not int or n < 2 for n in counts) or sum(counts) != row["nobs"]):
        raise ValueError("unverified group comparison")
    effect = row["effect"]
    values = [(f"Mean for {first} (n={counts[0]})", effect[f"mean_{first}"]),
              (f"Mean for {second} (n={counts[1]})", effect[f"mean_{second}"]),
              ("Mean difference (second minus first)", effect["difference"])]
    if row["statistic"] is not None and row["p_value"] is not None:
        values.extend([("Welch t (first minus second)", row["statistic"]), ("Two-sided p", row["p_value"])])
    elif row["statistic"] is not None or row["p_value"] is not None or not row["warnings"]:
        raise ValueError("missing test result")
    if any(type(v) not in (int, float) or not math.isfinite(v) for _, v in values):
        raise ValueError("non-finite result")
    if row["statistic"] is None:
        values.append(("Welch t and p", "Unavailable"))
    if row["warnings"]:
        values.append(("Welch warning", ", ".join(row["warnings"])))
    return [{"label": label, "value": value, "refs": [ref]} for label, value in values], min(counts), False


def _treatment_fields():
    from .agent.p7_pack_registry import p7_request_schema

    contract = p7_request_schema("treatment_effects.estimate").field_schemas()
    bindings = contract["column_bindings"]["properties"]
    options = contract["options"]["properties"]
    return {
        "treatment": {**bindings["treatment"], "title": "Treatment (0 or 1)", "x-column": True},
        "outcome": {**bindings["outcome"], "title": "Outcome", "x-column": True},
        "covariates": {**bindings["covariates"], "title": "Adjustment variables", "x-column": True, "uniqueItems": True},
        "estimand": {**options["estimand"], "title": "Target population"},
        "method": {**options["method"], "title": "Estimator",
                   "description": "Distinct numeric columns, complete 0/1 treatment. IPW/AIPW influence SEs, RA bootstrap."}}


def _treatment_step(intent):
    return {"step_id": "effect", "operation_id": "treatment_effects.estimate", "spec": {
        "input_mode": "frame", "column_bindings": {k: intent[k] for k in ("treatment", "outcome", "covariates")},
        "options": {k: intent[k] for k in ("estimand", "method")}}}


def _treatment(intent, target, frame):
    from .agent.p7_pack_registry import p7_pack_registry

    step = _treatment_step(intent)
    op = step["operation_id"]
    try:
        p7_pack_registry.get(op).preflight_inputs(frame, {"operation_id": op, **step["spec"]})
    except ValueError as exc:
        raise OperationValidationError(str(exc)) from exc
    return [step], [
        "One independent unit per complete row. Treatment 1 versus 0. Numeric controls enter linearly.",
        "Overlap, no unmeasured confounding and no interference require subject-matter justification.",
        ("Regression adjustment uses bootstrap standard errors with 500 draws requested."
         if intent["method"] == "ra" else
         "Propensities are clipped at 0.01 and 0.99. Standard errors use the influence function.")]


def _treatment_results(root, record, intent):
    from .agent.completion_fit_receipt import single_capability_result
    from .contracts.treatment_effects import inference_label, validate_treatment_effects_result

    packet, ref = single_capability_result(root, record, _treatment_step(intent), pack_family="treatment_effects")
    validate_treatment_effects_result(packet)
    row, inference = packet["result"], inference_label(packet)
    counts = (row["treated_rows"], row["control_rows"])
    if (not inference or any(row[k] != intent[k] for k in ("method", "estimand"))
            or any(row[k + "_column"] != intent[k] for k in ("treatment", "outcome"))
            or row["covariate_columns"] != intent["covariates"]
            or set(record.preconditions["design_column_types"]) != {
                intent["treatment"], intent["outcome"], *intent["covariates"]}
            or any(type(n) is not int or n < 1 for n in counts) or sum(counts) != packet["n_observations"]):
        raise ValueError("unverified treatment effect")
    values = [(intent["estimand"], row["estimate"]), ("Standard error", row["std_error"]),
              ("Interval lower", row["ci_lower"]), ("Interval upper", row["ci_upper"]),
              ("Observations used", sum(counts)), ("Treated", counts[0]), ("Controls", counts[1])]
    if row.get("missing_rows"):
        values.append(("Incomplete rows excluded", row["missing_rows"]["rows_total"] - sum(counts)))
    if row.get("overlap"):
        values.append(("At propensity bounds", row["overlap"]["rows_at_trim_bound"]))
    if not all(type(v) in (int, float) and math.isfinite(v) for _, v in values):
        raise ValueError("non-finite treatment effect")
    values.append(("Inference", inference))
    return [{"label": k, "value": v, "refs": [ref]} for k, v in values], min(counts), True


def _synthetic(intent, target, frame):
    from .agent.p7_pack_adapters.synthetic_power import P7PackAdapterError, synthetic_assignment

    outcomes = [intent["outcome"]]
    options = {key + "_column": intent[key] for key in ("unit", "time", "treated_indicator", "post_indicator")}
    try:
        options.update(synthetic_assignment(frame, outcomes, options))
    except P7PackAdapterError as exc:
        raise OperationValidationError(str(exc)) from exc
    return [{"step_id": "synthetic", "operation_id": "synthetic_control.fit", "spec": {
        "input_mode": "typed", "column_bindings": {"outcomes": outcomes}, "options": options}}], [
        "All other units are donors. Use the full workflow for a restricted pool or window.",
        "Assess pre-treatment fit, spillovers and other simultaneous interventions before causal interpretation."]


DESIGNS = MappingProxyType({
    "difference_in_differences": Design("Difference in differences", {
        "outcome": _column("Outcome"), "group": _column("Group"), "time": _column("Time"),
        "treated_group": _level("Treated group"), "post_period": _level("Post period"),
        "control_group": _level("Control group"), "pre_period": _level("Pre period")},
        _difference, "Finite numeric outcome, two groups and two periods, all four cells on complete rows. "
        "Two periods cannot test parallel trends.", ("statistical.explore",),
        ("control_group", "pre_period"), _did_results, descriptive_below=WorkbenchConfig().min_model_n, minimum_rows=4),
    "compare_means": Design("Compare group means", {"outcome": _column("Outcome"), "group": _column("Group")},
        _means, "Welch requires a numeric outcome and a distinct group column with exactly two independent groups on complete rows, at least two rows each.",
        ("test.t_tests",), results=_mean_results, minimum_rows=4),
    "iv_first_stage": Design("Inspect IV first stage", {
        "model_ref": {"type": "string", "pattern": "^model:[^/\\\\]+$", "title": "IV model", "x-model": True}},
        _first_stage, "Requires an existing IV model on this run. Strength cannot establish exogeneity.",
        ("iv.first_stage",)),
    "compare_binary_specs": Design("Compare binary response models", {
        "outcome": _column("Outcome"), "predictors": {"type": "array", "items": _column("Predictor"),
        "title": "Predictors", "minItems": 1, "uniqueItems": True, "x-column": True}},
        _binary, "Both 0/1 outcome values required. Compare on the probability scale.",
        ("model.genesis", "postestimation.margins", "report.compose")),
    "treatment_effect": Design("Estimate a treatment effect", _treatment_fields(), _treatment,
        "Numeric roles and both 0/1 treatment values on complete rows. Justify overlap and no unmeasured confounding.",
        ("treatment_effects.estimate",), results=_treatment_results),
    "synthetic_control": Design("Synthetic control with all other units", {
        "outcome": _column("Outcome"), "unit": _column("Unit"), "time": _column("Numeric period"),
        "treated_indicator": {**_column("Treated unit indicator"),
                              "description": "One unit always 1, all other units 0 and used as donors."},
        "post_indicator": {**_column("Post-treatment indicator"),
                           "description": "All periods. Common switch from 0 to 1."}},
        _synthetic, "Balanced long panel, 2+ donors, 2+ pre periods. Bind unit and post flags, never guess labels.",
        ("synthetic_control.fit",), minimum_rows=9),
})


def require_design(name):
    if not isinstance(name, str) or name not in DESIGNS:
        raise OperationValidationError("Choose a declared research design.")
    return DESIGNS[name]


def design_contract(name):
    spec = require_design(name)
    return {"id": name, "title": spec.title, "schema": dict(deepcopy(spec.schema(name)), description=spec.checks)}


def catalog():
    return [design_contract(name) for name in DESIGNS]


def agent_intent_schema():
    """Retain validation and method constraints without the local form's presentation hints."""
    branches = []
    for item in catalog():
        schema = item["schema"]
        schema.pop("description")
        for field in schema["properties"].values():
            for key in ("title", "x-column", "x-model"):
                field.pop(key, None)
            if "items" in field:
                field["items"].pop("title", None)
        branches.append(schema)
    from .research_orchestration import COMPOSE_SCHEMA
    return {"oneOf": [*branches, deepcopy(COMPOSE_SCHEMA)]}


def compile_intent(intent, target, frame, *, project_root=None):
    name = intent.get("design") if isinstance(intent, dict) else None
    if name == "compose":
        from .research_orchestration import compile_goals

        return compile_goals(intent, frame, project_root=project_root, target=target)
    spec = require_design(name)
    from .research_orchestration import validate_bindings

    validate_bindings(spec.schema(name), intent)
    columns = {}
    issues = []
    for key, field in spec.fields.items():
        value = intent.get(key)
        if field.get("x-column"):
            for index, column in enumerate(value if isinstance(value, list) else [value]):
                role = f"{key}[{index}]" if isinstance(value, list) else key
                if column in columns:
                    issues.append(f"{role} duplicates {columns[column]}")
                elif column not in frame:
                    issues.append(f"{role} is absent from the selected source")
                columns.setdefault(column, role)
        if isinstance(value, float) and not math.isfinite(value):
            raise OperationValidationError(f"Select a finite level for {key}.")
    if issues:
        from .agent.bounds import listed

        raise OperationValidationError("Bind each role to a distinct existing column. " + listed(issues, 4, separator=". ") + ".")
    resolved = deepcopy(intent)
    steps, limits = spec.build(resolved, target, frame)
    return steps, {"intent": resolved, "assumptions": limits}, {col: str(frame[col].dtype) for col in columns}


def summary(root, research, record, *, for_agent=False):
    if for_agent and research["intent"]["design"] == "compose":
        return {"intent": {"design": "compose"}, "assumptions": list(research["assumptions"]),
                "input_checks": deepcopy(research["input_checks"])}
    result = deepcopy(research)
    design = result["intent"]["design"]
    project = None if design == "compose" else DESIGNS[design].results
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
    steps, research, types = compile_intent(intent, target, frame, project_root=root)
    if intent.get("design") != "compose":
        validate_workflow_steps(steps, available_columns=list(frame.columns))
        from .agent.postestimation_steps import check_default_model_owners

        check_default_model_owners(root, target["run_id"], steps)
    return {**arguments, "changes": {"steps": steps},
            "preconditions": {**arguments["preconditions"], "research": research, "design_column_types": types},
            "expected_effect": arguments.get("expected_effect") or [WORKFLOW_STEP_SPEC_CONTRACTS[step["operation_id"]].summary for step in steps],
            "risks": [*arguments.get("risks", []), *research["assumptions"]]}, context["source_sha256"], frame
