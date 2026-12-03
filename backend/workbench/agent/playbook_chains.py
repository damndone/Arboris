"""Expand supported statistical designs before normal workflow admission."""

import json
from decimal import Decimal

from ..contracts.common.errors import OperationValidationError


def fit_reference(*, session_id, command_id, source, inspected_address, playbook_id):
    """Bind the delivered source and inspected address to one command and design."""
    from ..canonical import sha256_canonical

    return sha256_canonical({"kind": "workbench.fit_reference.v1", "session_id": session_id,
                             "command_id": command_id, "source": source,
                             "inspected_address": inspected_address, "playbook_id": playbook_id})


def verify_fit_reference(repository, session_id, command_id, arguments, reference):
    from .prefetch_design import delivered_design_advice
    from .tools import ToolVisibleError

    target, pins = arguments["target"], arguments["preconditions"]
    fields = ("active_head_run_id", "context_version", "context_fingerprint", "owner_resolution")
    if not all(isinstance(pins.get(k), str) and pins[k] for k in fields):
        raise ToolVisibleError("The current source has no complete fit address.")
    address = {"target": {k: target[k] for k in ("run_id", "node_ref")},
               "preconditions": {k: pins[k] for k in fields}}
    source = {**address["target"], "artifact_id": target["artifact_id"], "sha256": pins["source_artifact_fingerprint"]}
    receipt = delivered_design_advice(repository, session_id, source=source)
    playbook_id = arguments["changes"]["playbook"]["id"]
    if (not receipt or receipt["advice"].get("playbook_id") != playbook_id
            or fit_reference(session_id=session_id, command_id=command_id, source=source,
                             inspected_address=address, playbook_id=playbook_id) != reference):
        raise ToolVisibleError("The fit reference no longer matches the delivered design or the selected source.")


def _existing_logit_report(arguments, playbook, packet):
    facts = json.loads(packet)["context"]["observations"] if packet else {}
    model, source = facts.get("model", {}), facts.get("source", {})
    target = arguments["target"]
    variable, delta = playbook.get("variable"), playbook.get("delta")
    ref = playbook.get("model_ref")
    if (set(playbook) != {"id", "model_ref", "variable", "delta"} or model.get("model_type") != "logit"
            or not isinstance(ref, str) or not ref.startswith("model:") or ref != model.get("node_ref")
            or target.get("run_id") != source.get("run_id") or target.get("node_ref") not in (source.get("node_ref"), ref)
            or target.get("artifact_id") not in (None, source.get("artifact_id"))):
        raise OperationValidationError("Select the source-bound fitted Logit. If a fit is needed, request model.rerun separately.")
    if not isinstance(variable, str):
        raise OperationValidationError("Select a predictor by its recorded column name.")
    signed = facts.get("probability_change", {}).get(variable, {}).get(model.get("outcome"), {}).get("delta")
    if (variable not in model.get("predictors", ()) or signed is None or type(delta) not in (int, float)
            or not Decimal(str(delta)).is_finite() or Decimal(str(delta)) != Decimal(signed) or delta == 0):
        raise OperationValidationError("Confirm the predictor, recorded unit, signed change and positive outcome.")
    comparison = {"step_id": "comparison", "operation_id": "postestimation.discrete_change",
                  "spec": {"model_ref": ref, "variable": variable, "delta": delta, "at": "observed_average"}}
    report = {"step_id": "report", "operation_id": "report.compose", "depends_on": ["comparison"],
              "spec": {"required_steps": ["comparison"], "result_refs": [
                  {"run_id": source["run_id"], "artifact_id": ref.removeprefix("model:"), "role": "primary"}]}}
    return {**arguments, "changes": {"steps": [comparison, report]},
            "preconditions": {**arguments.get("preconditions", {}), "source_artifact_fingerprint": source["sha256"]}}


def bind_two_period_workflow(arguments, root):
    """Use the normal admission source read once for both the design and the step contracts."""
    from ..statistical_exploration import resolve_statistical_source
    from .workflow_contracts import validate_workflow_steps

    playbook = arguments["changes"]["playbook"]
    target = arguments["target"]
    if root is None or set(arguments["changes"]) != {"playbook"}:
        raise OperationValidationError("Select a registered dataset and supply one two-period playbook.")
    context, frame = resolve_statistical_source(root, source_run_id=target["run_id"], source_node_id=target["node_ref"],
                                                source_artifact_id=target["artifact_id"])
    if context["source_sha256"] != arguments["preconditions"]["source_artifact_fingerprint"]:
        raise OperationValidationError("The selected dataset changed. Inspect the current source.")
    steps, limits = _two_period_steps(playbook, frame)
    dtypes = {playbook[role]: str(frame[playbook[role]].dtype) for role in ("outcome", "group", "period")}
    validate_workflow_steps(steps, available_columns=list(frame.columns))
    return {**arguments, "changes": {"steps": steps},
            "preconditions": {**arguments["preconditions"], "design_column_types": dtypes},
            "risks": [*arguments.get("risks", []), *limits]}, context["source_sha256"]


def _two_period_steps(playbook, frame):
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
    groups = [playbook["control"], playbook["treated"]]
    periods = [playbook["pre"], playbook["post"]]
    for col, levels in ((group, groups), (period, periods)):
        if isinstance(levels[0], str) != isinstance(levels[1], str):
            raise OperationValidationError(f"Select two comparable numeric or string levels for {col}.")
        if (levels[0] == levels[1] or pd.api.types.is_bool_dtype(frame[col])
                or (complete & ~frame[col].isin(levels)).any()):
            raise OperationValidationError(f"{col} must contain exactly the two declared levels in the complete sample.")
    cells = frame[outcome].groupby([frame[group], frame[period]], observed=True, sort=False).count()
    if int(cells.gt(0).sum()) != 4:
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
        "model_family": "ols", "branches": [{"branch_id": "main", "outcome": outcome,
                                            "predictors": [*predictors, interaction]}]}})
    return steps, limits


def expand_workflow_playbook(arguments, *, packet=None):
    changes = arguments.get("changes")
    if not isinstance(changes, dict) or "playbook" not in changes:
        return arguments
    if set(changes) != {"playbook"}:
        raise OperationValidationError("Supply either a playbook or explicit workflow steps.")
    playbook = changes["playbook"]
    if isinstance(playbook, dict) and playbook.get("id") == "logit_change_report":
        return _existing_logit_report(arguments, playbook, packet)
    if not isinstance(playbook, dict) or playbook.get("id") != "binary_response":
        raise OperationValidationError("Expected the binary_response playbook.")
    if set(playbook) - {"id", "outcome", "predictors"}:
        raise OperationValidationError("Unknown binary_response playbook field.")
    outcome = playbook.get("outcome")
    predictors = playbook.get("predictors")
    if not isinstance(outcome, str) or not outcome.strip():
        raise OperationValidationError("The playbook requires an outcome column.")
    if not isinstance(predictors, list) or not predictors or not all(
        isinstance(column, str) and column.strip() for column in predictors
    ):
        raise OperationValidationError("The playbook requires predictor columns.")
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
    return {**arguments, "changes": {"steps": steps}}
