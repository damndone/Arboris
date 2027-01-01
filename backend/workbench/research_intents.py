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
    requires_sample_check: bool = False

    def schema(self, name):
        return {"type": "object", "additionalProperties": False,
                "properties": {"design": {"const": name}, **self.fields},
                "required": ["design", *(key for key in self.fields if key not in self.optional)]}


def _column(title):
    return {"title": title, "type": "string", "minLength": 1, "x-column": True}


def _level(title):
    return {"title": title, "anyOf": [{"type": "string", "minLength": 1}, {"type": "number"}]}


def two_period_steps(playbook, frame, *, minimum_fit_n):
    import numpy as np
    import pandas as pd

    outcome, group, period = (playbook[k] for k in ("outcome", "group", "period"))
    if len({outcome, group, period}) != 3 or any(col not in frame for col in (outcome, group, period)):
        raise OperationValidationError("Select three distinct existing outcome, group and period columns.")
    columns = [outcome, group, period]
    complete = frame[outcome].notna() & frame[group].notna() & frame[period].notna()
    complete_n = int(complete.sum())
    if (not pd.api.types.is_numeric_dtype(frame[outcome]) or pd.api.types.is_bool_dtype(frame[outcome])
            or (complete & ~np.isfinite(frame[outcome])).any()):
        raise OperationValidationError("Select a finite numeric outcome on the common complete sample.")
    for col, role, given in ((group, "control", "treated"), (period, "pre", "post")):
        if playbook[role] is None:
            other = complete & frame[col].ne(playbook[given])
            if not other.any():
                raise OperationValidationError(f"Select two distinct observed levels for {col}.")
            level = frame[col].iloc[other.argmax()]
            if isinstance(level, np.generic):
                level = level.item()
            if type(level) not in (int, float, str) or (isinstance(level, float) and not np.isfinite(level)):
                raise OperationValidationError(f"Use finite numeric or text levels for {col}.")
            playbook[role] = level
    groups = [playbook["control"], playbook["treated"]]
    periods = [playbook["pre"], playbook["post"]]
    for col, levels in ((group, groups), (period, periods)):
        if isinstance(levels[0], str) != isinstance(levels[1], str):
            raise OperationValidationError(f"Select two comparable numeric or string levels for {col}.")
        if (levels[0] == levels[1] or pd.api.types.is_bool_dtype(frame[col])
                or (complete & ~frame[col].isin(levels)).any()):
            raise OperationValidationError(f"{col} must contain exactly the two declared levels in the complete sample.")
    from .data_v2 import numeric_crosstab

    cells = numeric_crosstab(frame[group], frame[period], max_levels=2,
                             selection=complete.to_numpy(dtype=bool, copy=False))
    if cells is None:
        cells = frame[outcome].groupby([frame[group], frame[period]], observed=True, sort=False).count()
    if np.count_nonzero(cells.to_numpy()) != 4:
        raise OperationValidationError("All four group-by-period cells need outcome observations.")
    steps = []
    limits = []
    parent = None
    if complete_n != len(frame):
        parent = "complete_sample"
        steps.append({"step_id": parent, "operation_id": "data.subset", "spec": {
            "columns": columns, "filters": [{"column": col, "op": "not_missing"} for col in columns]}})
        limits.append(f"All steps exclude the same {len(frame) - complete_n} rows missing the outcome, group or period.")
    for name, level in zip(("pre", "post"), periods):
        steps.append({"step_id": name, "operation_id": "statistical.explore",
                      **({"depends_on": [parent]} if parent else {}),
                      "spec": {"operation": "summarize", "selected_columns": [outcome],
                               "filters": [{"column": period, "operator": "eq", "value": level}],
                               "options": {"group_by": group, "group_values": groups}}})
    if complete_n == 4:
        limits.append("One observation per cell supports only the descriptive contrast: treated post minus pre "
                      "less control post minus pre. Cell means alone cannot support unit-level inference.")
        return steps, limits
    if complete_n < minimum_fit_n:
        limits.append(f"Only {complete_n} complete observations. The modeling minimum is {minimum_fit_n}. "
                      "Only the descriptive contrast is available. No regression or standard error.")
        return steps, limits
    limits.append("Inference requires unit-level observations. A causal interpretation requires parallel trends "
                  "and no concurrent group-specific shocks.")
    used = set(frame.columns)
    predictors = []

    def recipe(name, operation, inputs, parameters):
        nonlocal parent
        output = name
        suffix = 2
        while output in used:
            output = f"{name}_{suffix}"
            suffix += 1
        used.add(output)
        step = {"step_id": name, "operation_id": "data.feature_recipe", "spec": {
            "recipe_id": name, "recipe_operation_id": operation, "inputs": inputs, "output": output,
            "parameters": parameters}}
        if parent:
            step["depends_on"] = [parent]
        steps.append(step)
        parent = name
        return output

    for col, levels, name in ((group, groups, "did_treated"), (period, periods, "did_post")):
        if levels == [0, 1] and pd.api.types.is_numeric_dtype(frame[col]):
            predictors.append(col)
        else:
            mapping = {str(int(v) if isinstance(v, float) and v.is_integer() else v): i for i, v in enumerate(levels)}
            predictors.append(recipe(name, "recode", [col], {"input": col, "mapping": mapping}))
    interaction = recipe("did_interaction", "interaction", predictors, {"left": predictors[0], "right": predictors[1]})
    steps.append({"step_id": "fit", "operation_id": "model.genesis", "depends_on": [parent], "spec": {
        "model_family": "ols", "covariance": "unadjusted", "branches": [{
            "branch_id": "main", "outcome": outcome, "predictors": [*predictors, interaction]}]}})
    return steps, limits


def _design(intent):
    return {"id": "two_group_two_period", "outcome": intent["outcome"], "group": intent["group"],
            "period": intent["time"], "control": intent.get("control_group"), "treated": intent["treated_group"],
            "pre": intent.get("pre_period"), "post": intent["post_period"]}


def _difference(intent, target, frame):
    design = _design(intent)
    steps, limits = two_period_steps(design, frame, minimum_fit_n=WorkbenchConfig().min_model_n)
    intent.update(control_group=design["control"], pre_period=design["pre"])
    limits.append("Two periods cannot verify parallel trends or rule out group-specific shocks. "
                  "Unadjusted OLS standard errors assume independent, homoskedastic errors.")
    return steps, limits


def _means(intent, target, frame):
    outcome, group = intent["outcome"], intent["group"]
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


def binary_response_steps(outcome, predictors):
    steps = []
    for step_id, family in (("primary", "logit"), ("sensitivity", "probit")):
        spec = {"model_family": family, "branches": [
            {"branch_id": "main", "outcome": outcome, "predictors": list(predictors)}]}
        steps.append({"step_id": step_id, "operation_id": "model.genesis", "spec": spec})
    steps.append({"step_id": "margins", "operation_id": "postestimation.margins",
                  "depends_on": ["primary"], "spec": {
                      "model_ref": "step:primary:main", "variables": list(predictors), "at": "average"}})
    sources = ["primary", "sensitivity", "margins"]
    steps.append({"step_id": "report", "operation_id": "report.compose", "depends_on": sources,
                  "spec": {"required_steps": list(sources)}})
    return steps


def _binary(intent, target, frame):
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
    return binary_response_steps(intent["outcome"], intent["predictors"]), [
        "Compare effects on the probability scale. Link coefficients use different scales."]


def _did_results(root, record, intent):
    from .services.results_service import two_period_results

    return two_period_results(root, record, _design(intent))


def _mean_results(root, record, intent):
    from .contracts.model.presentation import checked_probability
    from .services.results_service import single_capability_result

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
    if row["statistic"] is not None:
        values.append(("Welch t (first minus second)", row["statistic"]))
    if any(type(v) not in (int, float) or not math.isfinite(v) for _, v in values):
        raise ValueError("non-finite result")
    probability = checked_probability(row)
    if row["statistic"] is not None and probability is not None:
        values.append(("Two-sided p", probability))
    elif row["statistic"] is None and row["p_value"] is None and "log_p_value" not in row and row["warnings"]:
        values.append(("Welch t and p", "Unavailable"))
    else:
        raise ValueError("missing test result")
    if row["warnings"]:
        values.append(("Welch warning", ", ".join(row["warnings"])))
    return [{"label": label, "value": value, "refs": [ref]} for label, value in values], min(counts), False


def _treatment_fields():
    from .services.operation_catalog import research_contract

    contract = research_contract("treatment_effects.estimate").pack.request_schema.field_schemas()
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
    step = _treatment_step(intent)
    return [step], [
        "One independent unit per complete row. Treatment 1 versus 0. Numeric controls enter linearly.",
        "Overlap, no unmeasured confounding and no interference require subject-matter justification.",
        ("Regression adjustment uses bootstrap standard errors with 500 draws requested."
         if intent["method"] == "ra" else
         "Propensities are clipped at 0.01 and 0.99. Standard errors use the influence function.")]


def _treatment_results(root, record, intent):
    from .services.results_service import single_capability_result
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
    from .research_contracts import P7PackAdapterError, synthetic_assignment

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
        ("test.t_tests",), results=_mean_results, minimum_rows=4, requires_sample_check=True),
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
        ("treatment_effects.estimate",), results=_treatment_results, requires_sample_check=True),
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
    from .research_orchestration import review_operation, validate_bindings

    validate_bindings(spec.schema(name), intent, path="intent")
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
        summary = ". ".join(issues[:4])
        if len(issues) > 4:
            summary += f" and {len(issues) - 4} more"
        raise OperationValidationError(f"Bind each role to a distinct existing column. {summary}.")
    resolved = deepcopy(intent)
    steps, limits = spec.build(resolved, target, frame)
    return review_operation(resolved, steps, frame, project_root=project_root, target=target,
                            assumptions=limits, roles=columns, require_sample=spec.requires_sample_check)


def summary(root, research, record, *, for_agent=False):
    if for_agent and research["intent"]["design"] == "compose":
        return {"intent": {"design": "compose"}, "assumptions": list(research["assumptions"]),
                "input_checks": deepcopy(research["input_checks"])}
    result = deepcopy(research)
    design = result["intent"]["design"]
    project = None if design == "compose" else DESIGNS[design].results
    if project and record and record.status == "completed":
        from .repository.operation_records import completed_steps

        try:
            if completed_steps(record) is None:
                raise ValueError("Inconsistent research receipt")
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
    operation = compile_intent(intent, target, frame, project_root=root)
    return {**arguments, "changes": {"steps": operation.steps},
            "preconditions": {**arguments["preconditions"], **operation.preconditions()},
            "expected_effect": arguments.get("expected_effect") or operation.effects(),
            "risks": [*arguments.get("risks", []), *operation.research["assumptions"]]}, context["source_sha256"], frame
