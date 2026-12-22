"""Bound provider declarations and evidence views. All evidence here has passed egress."""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import NamedTuple

from ..egress import REQUEST_RESULT_REF, project_guarded_reference
from ..services.operation_presentation import workflow_receipt_owner, workflow_record_id
from .bounds import column_table, expand_column_table, head
from .fit_attention import split_attention
from .request_details import (
    STATE_NAME, FitReceipt, LocalOperationReference, ResultReference, ReviewResultReference, latest_tool_batch, registered_workflow_models,
    inspection_form, successful_output, successful_receipt, summarize_reference,
)


def names_2sls(question):
    if not isinstance(question, str):
        return False
    return bool(re.search(r"\b(?:2sls|two[- ]stage least squares)\b|两阶段最小二乘|二阶段最小二乘",
                          question, re.I | re.ASCII)
                and not re.search(r"\bgmm\b|generalized method of moments|广义矩", question, re.I | re.ASCII))


def approved_research_step_addresses(plan):
    """Compact handles for bound independent analysis in this session's approved plan."""
    from .plans import delegable_research_steps

    addresses = [{"plan_step_id": step.step_id, "operation_ids": list(step.operation_ids), "status": step.status}
                 for step in delegable_research_steps(plan).values()]
    if not addresses:
        return None
    return {"role": "system", "name": "workbench_research_steps", "content": _json({
        "protocol_version": "bound-research-steps/v1", "observations": addresses})}


class _InspectedProposal(NamedTuple):
    """Internal egress marker; the guard consumes it before sending or auditing the request."""

    reference: str | None
    fields: dict
    requested_2sls: bool
    steps_sha256: str | None
    requested_step: str | None


project_guarded_reference.register(_InspectedProposal, summarize_reference)


def reference_snapshot(reference):
    """Preserve server-issued reference identity for strict offline comparisons."""
    if isinstance(reference, _InspectedProposal):
        return {**reference._asdict(), "reference": reference_snapshot(reference.reference)}
    if isinstance(reference, FitReceipt):
        return {**reference, "result_ref": reference_snapshot(reference["result_ref"])}
    if isinstance(reference, ResultReference):
        return {"kind": type(reference).__name__, "value": str(reference)}
    if reference is None:
        return None
    raise ValueError("Invalid result reference in recording.")


def continues_two_period_fit(messages, tools, source):
    """Allow one matched tool batch between acknowledged deliveries of the same fit."""
    from .initial_plan_facts import two_by_two_did_request
    from .tools import ToolCatalog

    batch = latest_tool_batch(messages, len(messages))
    if not batch:
        return False
    read_tools = (tools if isinstance(tools, ToolCatalog) else ToolCatalog.explicit(tools)).read_only_names()
    for call, result in batch[1]:
        name = result["name"]
        args = call.get("arguments", {})
        if not isinstance(args, dict):
            return False
        for scope in (args, args.get("source", {}), args.get("target", {}), args.get("preconditions", {})):
            if not isinstance(scope, dict):
                return False
            for key, expected in (("run_id", "run_id"), ("owner_run_id", "run_id"), ("active_head_run_id", "run_id"),
                                  ("node_ref", "node_ref"), ("node_id", "node_ref"), ("op_node_id", "node_ref"),
                                  ("artifact_id", "artifact_id"), ("source_artifact_fingerprint", "sha256")):
                if key in scope and scope[key] != source[expected]:
                    return False
        if name == "update_plan":
            planned = _saved_operations(result)
            if (not planned or not planned <= {"statistical.explore", "data.feature_recipe", "model.genesis",
                                               "data.subset", "operation.multi_step"}
                    or not planned & {"statistical.explore", "model.genesis", "operation.multi_step"}
                    or not two_by_two_did_request(args.get("question") or "")):
                return False
            plan_source = (args.get("completion") or {}).get("source") or {}
            if any(value != source.get(key) for key, value in plan_source.items()):
                return False
        elif name == "run_operation":
            try:
                receipt = json.loads(result["content"])
            except (KeyError, TypeError, ValueError):
                return False
            if not isinstance(receipt, dict) or receipt.get("ok") is not False or receipt.get("error") != "invalid_tool_arguments":
                return False
        elif name not in read_tools:
            return False
    return True


def _saved_operations(result):
    try:
        output = successful_output(result)
        plan = output["plan"]
        if output["saved"] is True and plan["status"] == "draft":
            return {operation for step in plan["steps"] if step.get("status") == "pending"
                    for operation in step.get("operation_ids", []) if isinstance(operation, str)}
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    return None


def _steps_digest(schema):
    try:
        steps = schema["properties"]["steps"]
    except (KeyError, TypeError):
        return None
    if not isinstance(steps, dict):
        return None
    encoded = json.dumps(steps, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _reuse_inspected_steps(output, proposal):
    """Reuse only an exact field declaration offered beside this guarded receipt."""
    contract = output.get("contract")
    operation = proposal.fields["operation_id"]
    if (not proposal.steps_sha256 or not isinstance(contract, dict)
            or contract.get("contract_owner") != "operation_registry" or contract.get("op_type") != operation
            or contract.get("schema_id") != f"{operation}@{output['operation']['operation_version']}"
            or output.get("omitted_sections") or output.get("truncated_sections")):
        return output
    vocabulary = contract.get("step_vocabulary")
    if not isinstance(vocabulary, dict) or vocabulary.get("unknown_step_operation_ids"):
        return output
    editable = contract.get("editable_schema")
    if _steps_digest(editable) != proposal.steps_sha256:
        from .toolsets import with_family_steps

        if not isinstance(editable, dict) or not isinstance(editable.get("properties"), dict):
            return output
        editable = {**editable, "properties": {**editable["properties"],
                                               "steps": with_family_steps(editable["properties"].get("steps"))}}
        if _steps_digest(editable) != proposal.steps_sha256:
            return output
    properties = editable["properties"]
    steps = properties["steps"]
    try:
        registered = steps["items"]["properties"]["operation_id"]["enum"]
    except (KeyError, TypeError):
        return output
    details = vocabulary.get("step_operations")
    if (isinstance(details, dict) and len(details) == 1
            and (not isinstance(registered, list) or next(iter(details)) not in registered)):
        return output
    if proposal.requested_step is not None:
        if (not isinstance(details, dict) or not isinstance(details.get(proposal.requested_step), dict)
                or not isinstance(registered, list) or proposal.requested_step not in registered):
            return output
    reference = {"published_in": f"run_operation.{operation}.changes.steps", "schema_sha256": proposal.steps_sha256}
    if len(_json(reference)) >= len(_json(steps)):
        return output
    editable = {**editable, "properties": {**properties, "steps": reference}}
    source = vocabulary.get("source")
    members = source.get("declarable_by") if isinstance(source, dict) else None
    if (isinstance(members, list) and isinstance(registered, list)
            and all(isinstance(name, str) for group in (members, registered) for name in group)):
        from ..research_orchestration import family_steps

        declared = set(members)
        included = declared | set(family_steps()) if "model.genesis" in declared else declared
        exceptions = {"all_step_operation_ids_except": [name for name in registered if name not in included]}
        if ([name for name in registered if name in declared] == members
                and len(_json(exceptions)) < len(_json(members))):
            vocabulary = {**vocabulary, "source": {**source, "declarable_by": exceptions}}
    return {**output, "contract": {**contract, "editable_schema": editable, "step_vocabulary": vocabulary}}


def inspected_proposal_fields(messages, run_schema, branches):
    """Bind one unread inspection batch, or one inspection followed by a saved draft."""
    new_question = bool(messages and messages[-1].get("role") == "user")
    end = len(messages) - new_question
    batch = latest_tool_batch(messages, end)
    if not batch:
        return messages
    pending = None
    if len(batch[1]) == 1 and batch[1][0][1]["name"] == "update_plan":
        pending = _saved_operations(batch[1][0][1])
        end -= 2
        if new_question or not pending or not (batch := latest_tool_batch(messages, end)) or len(batch[1]) != 1:
            return messages
    result = messages
    for index, (call, message) in enumerate(batch[1], end - len(batch[1])):
        if call["tool_id"] != "inspect_operation_contract":
            continue
        receipt = successful_receipt(message)
        if not receipt or message.get(REQUEST_RESULT_REF) and pending is None:
            continue
        output = receipt["output"]
        operation = output.get("operation")
        lookup = call.get("arguments", {})
        if not isinstance(operation, dict) or not isinstance(lookup, dict):
            continue
        operation_id = operation.get("operation_id")
        if not isinstance(operation_id, str) or pending is not None and operation_id not in pending:
            continue
        legacy = not lookup and "inspected_address" not in output
        if not legacy and not inspection_form(lookup, output):
            continue
        branch = branches.get(operation_id)
        if not branch:
            continue
        fields = branch["properties"]
        version = fields.get("operation_version", {}).get("const")
        if version is not None and version != operation.get("operation_version"):
            continue
        address = {"operation_id": operation_id, "required": branch.get("required", [])}
        for key in ("target", "preconditions"):
            spec = fields.get(key, {})
            if isinstance(spec.get("properties"), dict):
                required = spec.get("required", [])
                address[key] = {"required": required, "optional": [k for k in spec["properties"] if k not in required]}
                if spec.get("additionalProperties") is not False:
                    address[key]["additional_fields_allowed"] = True
        if "target" in address and "preconditions" in address:
            if "plan_step_id" in run_schema.get("properties", {}) and "plan_step_id" not in fields:
                address["omit_from_full_proposal"] = ["plan_step_id"]
            name = lookup.get("operation_id")
            child = name if name and name != operation_id else None
            if child is not None and child in branches:
                continue
            steps_sha256 = _steps_digest(fields.get("changes")) if pending is None and version and not legacy else None
            if result is messages:
                result = list(messages)
                user = next((m for m in reversed(messages) if m.get("role") == "user"), {})
                requested_iv = names_2sls(user.get("content")) and not any(
                    m.get("role") == "system" and m.get("name") == "workbench_fit_policy" for m in messages)
            result[index] = {**message, REQUEST_RESULT_REF: _InspectedProposal(
                message.get(REQUEST_RESULT_REF), address, requested_iv, steps_sha256, child)}
    return result


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


_IDENTITIES = ("status", "executed", "requires_confirmation", "confirmation_reason", "decision", "permission", "operation_id", "operation_record_id", "record_id", "artifact_id", "evidence_ref",
               "run_id", "model_id", "active_head_run_id", "owner_run_id", "op_node_id", "context_fingerprint",
               "proposal_id", "revision", "fingerprint", "plan_id", "version", "request_ref", "term", "estimate",
               "std_error", "p_value", "reason", "missing", "next_action")
_LINKS = ("delivery_check", "proposal", "plan", "models", "coefficients", "results", "artifacts", "steps",
          "requirements", "operation_requests", "contract", "datasets", "schema", "outputs")


def _evidence_preview(output, depth=0):
    if not isinstance(output, (list, dict)):
        return output if not isinstance(output, str) or len(output) <= 180 else None
    if depth >= 4:
        return None
    if isinstance(output, list):
        items = [_evidence_preview(value, depth + 1) for value in output[:2]]
        return [item for item in items if item is not None]
    preview = {}
    for key in (*_IDENTITIES, *_LINKS):
        if key in output:
            value = _evidence_preview(output[key], depth + 1)
            if value not in (None, {}, []):
                preview[key] = value
    return preview


def _selected(mapping, keys):
    return {key: mapping[key] for key in keys if isinstance(key, str) and key in mapping}


def _inspection_preview(output):
    preview = _evidence_preview(output)
    scope = _selected(output, ("run_ids", "unread_run_ids", "unknown_dataset_runs", "dataset_counts",
                               "inferential_tests_run_on_this_dataset", "dataset_guidance"))
    if scope:
        if len(_json(scope).encode()) <= 2048:
            preview.update(scope)
        elif "models" in output:
            preview.pop("models", None)
            preview["dataset_scope_omitted"] = True
    result = output.get("result_summary")
    if isinstance(result, dict):
        view = _selected(result, ("model_identity", "run_status", "trust_label", "iv_diagnostics"))
        checks = [item for item in result["checks"] if isinstance(item, dict)
                  and item.get("status") not in ("holds", "not_applicable")] if isinstance(result.get("checks"), list) else []
        if checks:
            view["checks"] = checks
        if view and len(_json(view).encode()) <= 4096:
            preview["result_summary"] = view
        elif "iv_diagnostics" in view:
            bounded = _selected(view, ("model_identity", "iv_diagnostics"))
            if len(_json(bounded).encode()) <= 4096:
                preview["result_summary"] = bounded

    contract = output.get("contract")
    if not isinstance(contract, dict):
        return preview
    view = _selected(contract, ("op_type", "schema_id", "family_switch_guidance", "family_switch_requirements"))
    requirements = view.pop("family_switch_requirements", None)
    if isinstance(requirements, dict) and len(requirements) <= 64:
        groups = {}
        for family, rule in requirements.items():
            if isinstance(rule, dict):
                group = groups.setdefault(_json(rule), {"families": [], "requirements": rule})
                group["families"].append(family)
        view["family_switch_rules"] = list(groups.values())
    vocabulary = contract.get("step_vocabulary")
    if isinstance(vocabulary, dict):
        selected = _selected(vocabulary, ("unknown_step_operation_ids", "covariance_by_family"))
        steps = vocabulary.get("step_operations")
        if isinstance(steps, dict) and len(steps) <= 12:
            signatures = {}
            descriptions = {}
            for operation, spec in steps.items():
                if not isinstance(spec, dict):
                    continue
                signatures[operation] = _selected(spec, ("required", "optional", "field_enums"))
                if isinstance(spec.get("fields"), dict):
                    descriptions[operation] = spec["fields"]
            if len(_json(descriptions).encode()) <= 1024:
                for operation, fields in descriptions.items():
                    signatures[operation]["fields"] = fields
            else:
                selected["fields_omitted"] = True
            selected["step_operations"] = signatures
        if selected:
            view["step_vocabulary"] = selected
    if view and len(_json(view).encode()) <= 4096:
        preview["contract"] = view
        preview.update(_selected(output, ("context_version", "owner_resolution")))
    return preview


def _fits_coefficient_budget(payload, models, limit):
    """Drop optional target IDs from projection copies before deferring numeric evidence."""
    if len(_json(payload).encode()) <= limit:
        return True
    removed = False
    for model in models:
        if "coefficient_selectors" in model:
            del model["coefficient_selectors"]
            removed = True
    return removed and len(_json(payload).encode()) <= limit


def _requested_coefficient_models(output):
    models = output.get("models")
    if not isinstance(models, list) or not models or len(models) > 8:
        return None
    keys = ("run_id", "model_id", "model_type", "nobs", "outcome", "by_group", "covariance",
            "confidence_interval", "inference", "multiple_imputation", "coefficients",
            "missing_terms", "omitted_terms", "evidence_ref", "coefficient_selectors")
    if not all(isinstance(model, dict) and isinstance(model.get("coefficients"), list)
               for model in models):
        return None
    rows = [_selected(model, keys) for model in models]
    if not _fits_coefficient_budget(rows, rows, 2048):
        return None
    for row, model in zip(rows, models):
        for key in ("iv_diagnostics", "coefficient_inference", "factorial_estimates"):
            facts = model.get(key)
            if isinstance(facts, dict) and len(_json(facts).encode()) <= 1536:
                row[key] = facts
    return rows


async def first_profile_address(runtime, root, session_id, source, signature):
    """Read only the selected node metadata and bind its registered source before use."""
    from .context_tools_support.registration import ADDRESS_PINS
    from .plan_preflight import registered_workflow_source

    target = {"run_id": source["run_id"], "node_ref": source["node_ref"]}
    result = await runtime.execute({
        "tool_id": "inspect_node_context", "tool_call_id": "first-profile-node",
        "arguments": {"run_id": source["run_id"], "node_id": source["node_ref"],
                      "active_head_run_id": source["run_id"]},
    }, session_id=session_id)
    output = result.output
    if (not result.ok or not isinstance(output, dict) or output.get("node", {}).get("kind") != "dataset_stage"
            or output.get("active_head_run_id") != source["run_id"]):
        return None
    address = output.get("inspected_address")
    if (not isinstance(address, dict) or address.get("target") != target
            or set(address.get("preconditions", {})) != set(ADDRESS_PINS)):
        return None
    try:
        if registered_workflow_source(root, target).view() != source:
            return None
    except (OSError, ValueError, KeyError, RuntimeError):
        return None
    return {"role": "system", "name": "workbench_source_address", "content": _json({
        "protocol_version": "fit-operation-contract/v1",
        "observations": {"inspected_address": address, "profile_signature": signature},
        "guidance": "Complete schema for this source. "
                    "Read only missing facts. Approval still applies.",
    })}


class FitContract(dict):
    """A verified fit address with its permitted form, before wire serialization."""

    def __init__(self, observations, guidance):
        super().__init__(role="system", name="workbench_fit_contract", content=_json({
            "protocol_version": "fit-operation-contract/v1", "observations": observations, "guidance": guidance}))
        self.fit_ref = observations.get("fit_ref")


async def first_fit_contract(runtime, tools, session_id, source, *, denied=False, playbook=None, command_id=None):
    """Read the current scoped contract locally before the first provider response."""
    schema = next((t["input_schema"] for t in tools if t["tool_id"] == "run_operation"), {})
    operation = "operation.multi_step"
    form = next((b for b in schema.get("oneOf", ())
                 if b.get("properties", {}).get("operation_id", {}).get("const") == operation), None)
    if not form or runtime is None:
        return None
    if denied:
        return {"role": "system", "name": "workbench_fit_policy", "content": _json({
            "protocol_version": "fit-operation-contract/v1",
            "observations": {"denied": True, "reason": "Project permissions deny the 2SLS workflow containing "
                             "model.genesis. This fit cannot be proposed for confirmation. Explain this limit "
                             "for the requested fit and do not retry it through a different tool."},
        })}
    props = form["properties"]
    if playbook:
        forms = props.get("changes", {}).get("properties", {}).get("playbook", {}).get("oneOf", [])
        compact = schema.get("properties", {}).get("playbook")
        if (not compact or compact not in forms or compact.get("properties", {}).get("id", {}).get("const") != playbook
                or not any(set(branch.get("required", ())) == {"fit_ref", "playbook"} for branch in schema["oneOf"])):
            return None
    result = await runtime.execute({
        "tool_id": "inspect_operation_contract", "tool_call_id": "first-fit-contract",
        "arguments": {"operation_id": operation, "step_operation_ids": ["model.genesis"],
                      "run_id": source["run_id"], "active_head_run_id": source["run_id"],
                      "node_id": source["node_ref"]},
    }, session_id=session_id)
    output = result.output
    if (not result.ok or not isinstance(output, dict) or output.get("owner_run_id") != source["run_id"]
            or output.get("active_head_run_id") != source["run_id"] or output.get("op_node_id") != source["node_ref"]
            or output.get("operation", {}).get("operation_id") != operation):
        return None
    fields = _inspected_proposal_address({
        "operation_id": operation, "target": props["target"], "preconditions": props["preconditions"],
    }, output, requested_2sls=not playbook)
    if playbook and "inspected_address" in fields:
        from .playbook_chains import fit_reference

        reference = fit_reference(session_id=session_id, command_id=command_id, source=source,
                                  inspected_address=fields["inspected_address"], playbook_id=playbook)
        return FitContract({"playbook_id": playbook, "fit_ref": reference,
                            "inspected_address": fields["inspected_address"]},
                           "Send only fit_ref and playbook to run_operation. Set playbook.id to playbook_id. "
                           "Bind the observed roles and levels in playbook (" + ", ".join(compact["required"]) + ").")
    if "iv_workflow_fields" not in fields or "inspected_address" not in fields:
        return None
    return FitContract({"operation_id": operation, "operation_version": output["operation"]["operation_version"],
                        "required": form["required"], "inspected_address": fields["inspected_address"],
                        "iv_workflow_fields": fields["iv_workflow_fields"]},
                       "For a requested fit with known column roles, submit run_operation for confirmation using this "
                       "inspected contract. Give each step a step_id. Bind only roles specified by the user.")


ADDRESS_ORDER = ("context_version", "context_fingerprint", "active_head_run_id", "owner_resolution")


def _workflow_builder(fields, output):
    """Describe the nesting and primitive types of a single inspected step without choosing column bindings."""
    if (fields.get("operation_id") != "operation.multi_step" or not isinstance(fields.get("required"), list)
            or "changes" not in fields["required"]
            or output.get("truncated_sections") or output.get("omitted_sections")):
        return None
    contract = output.get("contract")
    vocabulary = contract.get("step_vocabulary") if isinstance(contract, dict) else None
    steps = vocabulary.get("step_operations") if isinstance(vocabulary, dict) else None
    if not isinstance(steps, dict) or len(steps) != 1 or vocabulary.get("unknown_step_operation_ids"):
        return None
    name, details = next(iter(steps.items()))
    if not isinstance(details, dict) or not isinstance(name, str) or not name or len(name) > 160:
        return None
    types, required = details.get("field_types"), details.get("required")
    if not isinstance(types, dict) or not isinstance(required, list) or len(required) > 16:
        return None
    spec = {}
    for key in required:
        if not isinstance(key, str) or len(key) > 100 or types.get(key) not in (
                "boolean", "integer", "number", "string", "object", "array", "list"):
            return None
        spec[key] = "array" if types[key] == "list" else types[key]
    shape = {"operation_id": fields["operation_id"], "changes": {
        "steps": [{"step_id": "string", "operation_id": name, "spec": spec}]}}
    return shape if len(_json(shape)) <= 800 else None


def _inspected_proposal_address(fields, output, *, requested_2sls):
    operation = fields["operation_id"]
    declared_pins = {*fields["preconditions"].get("properties", {}), *fields["preconditions"].get("required", ()),
                     *fields["preconditions"].get("optional", ())}
    if operation == "operation.multi_step":
        contract = output.get("contract", {})
        vocabulary = contract.get("step_vocabulary", {}) if isinstance(contract, dict) else {}
        steps = vocabulary.get("step_operations", {}) if isinstance(vocabulary, dict) else {}
        genesis = steps.get("model.genesis", {}) if isinstance(steps, dict) else {}
        types = genesis.get("field_types", {}) if isinstance(genesis, dict) else {}
        if isinstance(types, dict) and types.get("branches") == "list":
            fields = {**fields, "branches[]": {"required": ["branch_id", "outcome", "predictors"],
                                              "branch_id": "unique, non-empty string"}}
        if requested_2sls and isinstance(types, dict) and all(types.get(k) == "list" for k in ("iv_endog", "iv_instruments", "branches")):
            fields = {**fields, "iv_workflow_fields": {
                "changes": "JSON object", "changes.steps": "array of workflow steps",
                "changes.steps[].step_id": "string",
                "changes.steps[].operation_id": "model.genesis",
                "changes.steps[].spec.model_family": "iv_2sls",
                "changes.steps[].spec.covariance": "robust for requested heteroskedasticity-robust standard errors",
                "changes.steps[].spec.iv_endog": "array of column names",
                "changes.steps[].spec.iv_instruments": "array of column names",
                "changes.steps[].spec.branches[].branch_id": "string",
                "changes.steps[].spec.branches[].outcome": "column name",
                "changes.steps[].spec.branches[].predictors": "array of exogenous control column names"}}
        allowed_nodes = {"model", "dataset_stage"}
        pins = {"active_head_run_id", "context_version", "context_fingerprint", "owner_resolution"}
    elif operation == "model.rerun":
        allowed_nodes, pins = {"model"}, {"active_head_run_id"}
    else:
        return fields
    node = output.get("node")
    if (set(fields["target"]["required"]) != {"run_id", "node_ref"} or not pins <= declared_pins
            or not isinstance(node, dict) or node.get("kind") not in allowed_nodes or node.get("id") != output.get("op_node_id")
            or not all(isinstance(output.get(key), str) and output[key] for key in {"owner_run_id", "op_node_id", *pins})):
        return fields
    return {**fields, "inspected_address": {
        "target": {"run_id": output["owner_run_id"], "node_ref": output["op_node_id"]},
        "preconditions": {key: output[key] for key in ADDRESS_ORDER if key in pins}}}


def _bounded_workflow_fits(steps):
    """Keep complete small estimates only when the branch and registered artifact agree.

    What each fit's checks found travels on the published receipt, so it
    is dropped here: a long finding never pushes the estimates over their budget.
    """
    fits = []
    for step in steps or ():
        if not isinstance(step, dict) or "model_estimates" not in step:
            continue
        if not (registered := registered_workflow_models(step)):
            return None
        estimates = step["model_estimates"]
        models, _ = split_attention(registered)
        fits.append({**_selected(step, ("step_id", "operation_id", "model_branches")),
                     "model_estimates": {**estimates, "models": models}})
    if not fits:
        return None
    models = (model for fit in fits for model in fit["model_estimates"]["models"])
    return fits if _fits_coefficient_budget(fits, models, 3072) else None


def _summary_cells(result):
    groups = result.get("groups")
    filters = result.get("filters")
    if (not isinstance(result.get("group_by"), str) or not isinstance(groups, list) or not 1 <= len(groups) <= 8
            or not isinstance(filters, list) or len(filters) > 4 or result.get("empty_group_values") != []):
        return None
    for item in filters:
        if (not isinstance(item, dict) or set(item) != {"column", "operator", "value"}
                or not isinstance(item["column"], str) or item["operator"] != "eq"
                or type(item["value"]) not in (int, str, bool, float)):
            return None
    cells = []
    for group in groups:
        if not isinstance(group, dict) or type(group.get("value")) not in (int, str, bool, float):
            return None
        cell = {"value": group["value"]}
        for name, stats in group.items():
            if name in {"value", "filtered_row_count", "missing_policy"}:
                continue
            if (not isinstance(stats, dict) or type(stats.get("obs")) is not int or stats["obs"] < 1
                    or type(stats.get("mean")) not in (int, float)
                    or (isinstance(stats["mean"], float) and not math.isfinite(stats["mean"]))):
                return None
            cell[name] = _selected(stats, ("obs", "mean"))
        if not 2 <= len(cell) <= 5:
            return None
        cells.append(cell)
    return {"group_by": result["group_by"], "filters": filters, "groups": cells}


def _summary_values(step, item):
    from ..contracts.treatment_effects import inference_label

    result = item.get("result")
    if not isinstance(result, dict):
        return None
    if (item.get("artifact_type") == "p7_analysis" and result.get("operation_id") == step.get("operation_id")
            and (label := inference_label(result))):
        return {"inference": label, "method": result["result"]["method"]}
    if (step.get("operation_id") == "statistical.explore" and item.get("artifact_type") == "statistical_exploration"
            and result.get("operation") == "summarize" and "group_by" in result):
        if result.get("schema_version") != "statistical-exploration.v1":
            return {}
        return _summary_cells(result) or {}
    return None


def _bound_to_step(step, item, record_id):
    ref = item.get("evidence_ref")
    return (step.get("status") == "completed" and isinstance(step.get("step_id"), str) and bool(step["step_id"])
            and item.get("available", True) is True
            and record_id is not None and isinstance(ref, dict) and ref.get("operation_record_id") == record_id
            and isinstance(item.get("artifact_id"), str) and bool(item["artifact_id"])
            and isinstance(item.get("artifact_type"), str) and bool(item["artifact_type"])
            and ref.get("artifact_id") == item["artifact_id"] and ref.get("artifact_type") == item["artifact_type"]
            and isinstance(ref.get("sha256"), str) and re.fullmatch("[a-f0-9]{64}", ref["sha256"]) is not None)


RESULT_BYTES = 4096
WORKFLOW_ARTIFACTS = 16


def _kept_result(result, room):
    if not isinstance(result, dict):
        return None
    size = len(_json(result).encode())
    return (result, size) if size <= room else None


def _workflow_evidence(steps, owner=None):
    """Keep only bound artifacts. A partial comparison invalidates its entire summary."""
    entries, room, summaries = [], RESULT_BYTES, []
    for step in steps or ():
        if summaries is None and len(entries) >= WORKFLOW_ARTIFACTS:
            break
        if isinstance(step, dict) and step.get("status") == "unverified":
            summaries = None
        if not isinstance(step, dict) or not isinstance(step.get("artifacts"), list):
            continue
        record = workflow_record_id(step, owner)
        for item in step["artifacts"]:
            if not isinstance(item, dict):
                continue
            bound = _bound_to_step(step, item, record)
            if summaries is not None and (cells := _summary_values(step, item)) is not None:
                if not bound or not cells or len(summaries) >= 4:
                    summaries = None
                else:
                    ref = _selected(item["evidence_ref"], ("operation_record_id", "artifact_id", "sha256"))
                    summaries.append({"step_id": step["step_id"], "evidence_ref": ref, **cells})
            if bound and len(entries) < WORKFLOW_ARTIFACTS:
                entry = {"step_id": step["step_id"],
                         **_selected(item["evidence_ref"], ("artifact_id", "artifact_type", "operation_record_id"))}
                if room and (kept := _kept_result(item.get("result"), room)):
                    entry["result"], room = kept[0], room - kept[1]
                entries.append(entry)
    view = {}
    if summaries and len(_json(summaries).encode()) <= 3072:
        view["workflow_summaries"] = summaries
    if entries:
        view["workflow_artifacts"] = entries
    return view


def _schema_preview(schema, *, retain_types):
    if not isinstance(schema, dict) or schema.get("available") is not True:
        return {}
    dataset = schema.get("dataset_node_id")
    view = {"dataset_node_id": dataset} if isinstance(dataset, str) and 0 < len(dataset) <= 180 else {}
    columns = expand_column_table(schema).get("columns")
    if not isinstance(columns, list) or not 0 < len(columns) <= 128:
        return view
    names = [item.get("name") for item in columns if isinstance(item, dict)]
    if (len(names) != len(columns) or not all(isinstance(name, str) and name for name in names)
            or len(_json(names).encode()) > 3072):
        return view
    if retain_types:
        fields = ("name", "dtype", "distinct_non_null")
        table = column_table({**_selected(schema, ("available", "row_count")),
                              "columns": [_selected(c, fields) for c in columns]})
        if len(_json(table).encode()) <= 3072:
            return {**view, "data_schema": table}
    groups = {}
    for item in columns:
        count = item.get("distinct_non_null")
        key = str(count) if type(count) is int and 0 <= count <= 2 else "unspecified"
        groups.setdefault(key, []).append(item["name"])
    if groups.keys() != {"unspecified"} and len(_json(groups).encode()) <= 3072:
        return {**view, "column_names_by_distinct_non_null": groups}
    return {**view, "column_names": names}


def summarize_guarded(message, reference, *, tool_id=None, workflow_steps=None):
    """Only summarize guarded successes. Withheld notices and corrective feedback stay verbatim."""
    content = message.get("content")
    if not isinstance(content, str):
        return message
    proposal = reference if isinstance(reference, _InspectedProposal) else None
    if proposal is not None:
        reference = proposal.reference
    summary = {"result_ref": reference, "detail": "inspect_request_details(references=[result_ref])"}
    if message.get("name") == STATE_NAME and message.get("role") == "system":
        if isinstance(reference, ReviewResultReference) and workflow_steps:
            return message
        from ..egress import OutcomeText

        if not isinstance(content, OutcomeText) or content.status != "completed" or len(content.receipt) > 450:
            return message
        summary["receipt"] = content.receipt
        if content.record_id:
            summary["operation_record_id"] = content.record_id
        if isinstance(reference, LocalOperationReference):
            fits = _bounded_workflow_fits(workflow_steps)
            fit_checks = content.checks
            summary.update(_workflow_evidence(workflow_steps, content.record_id))
            if fits:
                summary["workflow_fits"] = fits
            if fit_checks:
                summary["fit_checks"] = fit_checks
    elif message.get("role") == "tool":
        payload = successful_receipt(message)
        if not payload:
            return message
        output = payload["output"]
        if proposal is not None:
            original_output = output
            if proposal.reference is None and tool_id == "inspect_operation_contract":
                output = _reuse_inspected_steps(output, proposal)
            fields = _inspected_proposal_address(proposal.fields, output, requested_2sls=proposal.requested_2sls)
            if proposal.reference is None:
                if (output is not original_output and "inspected_address" in fields
                        and (shape := _workflow_builder(fields, output))):
                    fields = {**fields, "argument_types": shape}
                return {**message, "content": _json({**payload, "output": {**output, "proposal_fields": fields}})}
        if tool_id == "run_operation" and output.get("executed") is True:
            preview = _inspection_preview({k: v for k, v in output.items() if k != "results"})
            preview.update(_workflow_evidence(output.get("results"), workflow_receipt_owner(output)))
        else:
            preview = _inspection_preview(output)
        if tool_id in {"inspect_data_schema", "inspect_operation_contract"}:
            preview.update(_schema_preview(output.get("data_schema"), retain_types=tool_id == "inspect_operation_contract"))
        check = output.get("delivery_check")
        if (tool_id == "run_operation" and output.get("executed") is True
                and isinstance(check, dict) and "report_source_options" in check):
            from .report_source_options import projected_report_source_options

            selection = projected_report_source_options(check["report_source_options"])
            if selection and len(_json(selection).encode()) <= 4096:
                preview.setdefault("delivery_check", {})["report_source_options"] = selection
        if tool_id == "delegate_plan_step":
            preview.update(_selected(output, ("plan_step_id", "interpretation", "evidence_refs", "child_turn_id", "reused")))
        if tool_id == "inspect_operation_artifact":
            evidence = output.get("artifact_evidence")
            if (isinstance(evidence, dict) and isinstance(evidence.get("result"), dict)
                    and evidence["result"].get("contract") == "iv-first-stage.evidence.v1"):
                preview["artifact_evidence"] = evidence
            elif isinstance(evidence, dict):
                preview["artifact_evidence"] = _selected(evidence, ("available", "status", "evidence_ref"))
                from ..contracts.treatment_effects import inference_label

                result = evidence.get("result")
                if (evidence.get("available") is True and evidence.get("evidence_ref")
                        and isinstance(result, dict) and (label := inference_label(result))):
                    preview["artifact_evidence"]["inference"] = label
                if (evidence.get("available") is True and evidence.get("status") == "complete"
                        and (kept := _kept_result(result, RESULT_BYTES))):
                    preview["artifact_evidence"]["result"] = kept[0]
                selection = output.get("selection")
                if isinstance(selection, dict):
                    preview["selection"] = _selected(selection, (
                        "field", "status", "matched", "of", "non_scalar_or_missing", "values_omitted",
                    ))
                if "items_omitted_for_room" in (output.get("omitted_sections") or []):
                    preview["items_omitted_for_room"] = True
        if tool_id == "inspect_project_model_coefficients" and not preview.get("dataset_scope_omitted"):
            models = _requested_coefficient_models(output)
            if models is not None:
                preview["models"] = models
        if proposal is not None:
            preview["proposal_fields"] = fields
        available, available_omitted = head((key for key in output if key not in preview), 36)
        summary.update(ok=True, error=None, output=preview, available_fields=available,
                       **({"available_fields_omitted": available_omitted} if available_omitted else {}))
        if payload.get("already_answered_this_turn") is True:
            summary.update(_selected(payload, ("already_answered_this_turn", "guidance")))
    else:
        return message
    compact = _json(summary)
    if len(compact) >= len(content):
        return message
    if tool_id == "inspect_data_schema" and summary.get("output"):
        from ..research_actions import column_offers

        offers = column_offers(summary["output"])
        if offers:
            summary["output"].update(offers)
            compact = _json(summary)
    return {**message, "content": compact}
