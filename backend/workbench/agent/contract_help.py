"""What to write instead: help appended to a refusal of the Agent's own input.

Contract errors name what was wrong. The Agent also needs what is right, or it
guesses again: in the v1.9.1 smoke it wrote ``event_col`` for the Cox model's
``event_column`` and learned only that ``event_col`` was refused. The help is
read from the declarations the check used, so it cannot drift from them.
"""

from __future__ import annotations

import difflib
import json
import re

_UNKNOWN_OPTIONS = re.compile(r"model\.genesis (\S+) model_options does not accept field\(s\): (.+)$")
_MISSING_OPTIONS = re.compile(r"model\.genesis (\S+) model_options requires: ")


def _family_fields(family: str) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS

    contract = MODEL_FAMILY_CONTRACTS.get(family)
    if contract is None:
        return None
    return tuple(contract.model_options_fields), tuple(contract.model_options_required_fields)


def workflow_step_hint(operation_id: object) -> dict | None:
    from ..research_orchestration import family_steps
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    if not isinstance(operation_id, str) or (operation_id not in WORKFLOW_STEP_SPEC_CONTRACTS
                                             and operation_id not in family_steps()):
        return None
    return {"tool_id": "inspect_operation_contract", "arguments_patch": {
        "operation_id": "operation.multi_step", "step_operation_ids": [operation_id]}}


def workflow_input_detail(message, arguments):
    """Locate the rejected input on the submitted workflow without choosing data."""
    from .self_product_correction import self_product_detail

    if (squared := self_product_detail(message, arguments)) is not None:
        return squared
    source_fault = re.match(r"^workflow step (\S+) does not declare a source, so it reads the original table;", message)
    iv_type = re.fullmatch(r"model\.genesis field (iv_endog|iv_instruments) must be a list", message)
    if not (source_fault or iv_type):
        return None
    if not isinstance(arguments, dict) or arguments.get("operation_id") != "operation.multi_step":
        return None
    changes = arguments.get("changes")
    steps = changes.get("steps") if isinstance(changes, dict) else None
    if not isinstance(steps, list):
        return None
    if iv_type:
        field = iv_type.group(1)
        for i, step in enumerate(steps):
            if not isinstance(step, dict) or step.get("operation_id") != "model.genesis":
                continue
            spec = step.get("spec")
            if not isinstance(spec, dict) or spec.get("model_family") != "iv_2sls":
                continue
            prefix = f"arguments.changes.steps[{i}].spec"
            locations = [(prefix, spec)]
            if isinstance(spec.get("branches"), list):
                locations.extend((f"{prefix}.branches[{j}]", branch) for j, branch in enumerate(spec["branches"])
                                 if isinstance(branch, dict))
            for location, holder in locations:
                if field in holder and not isinstance(holder[field], list):
                    actual = {str: "string", dict: "object", bool: "boolean", int: "integer",
                              float: "number", type(None): "null"}.get(type(holder[field]), "unknown")
                    return {"path": f"{location}.{field}", "expected_type": "array", "actual_type": actual,
                            "message": f"Supply an array of column names at {prefix}.{field}. Keep the outcome and "
                                       "exogenous predictors inside spec.branches[].",
                            "retry_hint": workflow_step_hint("model.genesis")}
        return None
    if source_fault:
        matches = [(i, step) for i, step in enumerate(steps)
                   if isinstance(step, dict) and step.get("step_id") == source_fault.group(1)]
        if len(matches) != 1:
            return None
        index, consumer = matches[0]
        spec = consumer.get("spec")
        if not isinstance(spec, dict) or "source" in spec or "source" in consumer:
            return None
        path = f"arguments.changes.steps[{index}].spec.source"
        return {"path": path, "message": f"Declare the upstream input table at {path}. "
                "Set from_step to the step producing the intended input and output to produced_dataset. "
                "Check that the table includes every required transformation. depends_on orders steps; "
                "it does not combine independent tables. If both outputs are needed, declare how they form one input. "
                "When the steps it depends on each add columns to the same rows, chain them: each later one's "
                "spec.source names the step before it, and this step's source names the last. "
                "Ask if that choice is unclear.",
                "retry_hint": workflow_step_hint(consumer.get("operation_id"))}


def retry_hint_for(message: str) -> dict | None:
    for pattern in (r"^operation is not registered: (\S+)@", r"^(\S+)@\S+ is a workflow step"):
        match = re.match(pattern, message)
        if match:
            return workflow_step_hint(match.group(1))
    return None


def _ols_cluster_help() -> str:
    from ..contracts.model.ols import OLS_COVARIANCE_VALUES
    from .operation_schemas import _model_rerun_proposal_schema, model_rerun_change_fields

    if "clustered" not in OLS_COVARIANCE_VALUES:
        return ""
    fields = {"covariance", "entity_col"}
    if fields <= set(model_rerun_change_fields()):
        return " If clustered OLS standard errors are required, inspect model.rerun on the fitted OLS model for its covariance/entity_col patch."
    branches = _model_rerun_proposal_schema()["properties"]["changes"]["oneOf"]
    if any(fields <= set(branch.get("properties", {}))
           and "preconditions.analysis_loop" in branch.get("description", "") for branch in branches):
        return (
            ' Eligible unadjusted fit: model.rerun (inspect_request_details(tools=["run_operation"])). '
            "Bind source run/node, active head, changes.covariance=clustered, changes.entity_col=cluster column. "
            "Keep target.result_id or exact requested coefficient ID if no primary. For server-bound Analysis Loop "
            "the server creates preconditions.analysis_loop before approval. Do not invent it."
        )
    return ""


def help_for(message: str, *, allow_rerun: bool = True) -> str:
    """A sentence to append to ``message``, or ''."""

    first_line = str(message.splitlines()[0])[:1000] if message else ""
    hint = retry_hint_for(first_line)
    if hint is not None:
        steps = json.dumps(hint["arguments_patch"]["step_operation_ids"])
        return (" Read inspect_operation_contract with operation_id=operation.multi_step and "
                f"step_operation_ids={steps}; retain required source identity, then declare the step in changes.steps.")
    match = re.match(r"^model\.genesis (\S+) ", first_line)
    if match is None:
        return ""
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS

    family = match.group(1)
    contract = MODEL_FAMILY_CONTRACTS.get(family)
    if contract is None:
        return ""
    options = _help_for_options(first_line)
    parts = [f"{family} step.spec context fields: {', '.join(contract.context_spec_fields) or 'no fields'}."]
    if contract.required_spec_fields:
        parts.append(f"Context required ({contract.required_spec_field_mode}): {', '.join(contract.required_spec_fields)}.")
    parts.append("branches[].categorical is " + ("allowed" if contract.allows_categorical_terms else "not allowed") + ".")
    if not options:
        options = (f" {family} model_options accepts: {', '.join(contract.model_options_fields) or 'no fields'}"
                   + (f" (required: {', '.join(contract.model_options_required_fields)})" if contract.model_options_required_fields else "") + ".")
    if "cluster" in contract.model_options_fields and "clustered" in contract.genesis_covariances and (
        "does not accept panel entity_col or time_col" in first_line
    ):
        rerun = _ols_cluster_help() if allow_rerun and contract.clustered_rerun else ""
        return (options + f" For a new clustered {family} fit set covariance clustered and name the cluster "
                "column in model_options.cluster; entity_col and time_col declare a panel."
                + (" To cluster a fit that already exists:" + rerun if rerun else ""))
    cluster = _ols_cluster_help() if allow_rerun and contract.clustered_rerun and (
        "does not accept panel entity_col or time_col" in first_line
        or "cannot bind clustered covariance" in first_line
        or ("model_options does not accept" in first_line and "cluster" in first_line)
    ) else ""
    if cluster:
        return options + cluster
    return (options + " " + " ".join(parts)
            + ' Keep source identity. inspect_operation_contract(operation_id=operation.multi_step, step_operation_ids=["model.genesis"]).')


def _help_for_options(first_line: str) -> str:
    unknown = _UNKNOWN_OPTIONS.search(first_line)
    family = unknown.group(1) if unknown else (m.group(1) if (m := _MISSING_OPTIONS.search(first_line)) else None)
    fields = _family_fields(family) if family else None
    if not fields:
        return ""
    accepted, required = fields
    parts = [f"{family} model_options accepts: {', '.join(accepted) or 'no fields'}"
             + (f" (required: {', '.join(required)})" if required else "") + "."]
    if unknown:
        guesses = []
        for name in (item.strip() for item in unknown.group(2).split(",")):
            match = difflib.get_close_matches(name, accepted, n=1, cutoff=0.5)
            if match:
                guesses.append(f"{name} -> {match[0]}")
        if guesses:
            parts.append("Did you mean " + "; ".join(guesses) + "?")
    return " " + " ".join(parts)
