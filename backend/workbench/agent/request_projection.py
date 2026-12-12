"""Bound provider declarations and evidence views. All evidence here has passed egress."""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import NamedTuple

from ..egress import REQUEST_RESULT_REF, REQUEST_TOOL_OUT_OF_SCOPE
from .bounds import column_table, expand_column_table, head
from .fit_attention import read_fit_checks, split_attention
from .request_details import STATE_NAME, LocalOperationReference, ReviewResultReference, registered_workflow_models


def names_2sls(question):
    if not isinstance(question, str):
        return False
    return bool(re.search(r"\b(?:2sls|two[- ]stage least squares)\b|两阶段最小二乘|二阶段最小二乘",
                          question, re.I | re.ASCII)
                and not re.search(r"\bgmm\b|generalized method of moments|广义矩", question, re.I | re.ASCII))


def approved_research_step_addresses(repository, session_id):
    """Compact handles for bound independent analysis in this session's approved plan."""
    from ..analysis_ledger import step_category
    from .plans import PlanStore
    from .read_only_policy import READ_ONLY_CATEGORIES

    plan = PlanStore(repository.root).current(session_id)
    if not plan or plan.approved_version is None or plan.status not in {"approved", "completed"}:
        return None
    done = {step.step_id for step in plan.steps if step.status == "done"}
    addresses = []
    for step in plan.steps:
        if (step.proposal_ref and step.operation_ids and step.status in {"pending", "awaiting", "done"}
                and done.issuperset(step.depends_on)
                and all(step_category(op) in READ_ONLY_CATEGORIES for op in step.operation_ids)):
            addresses.append({"plan_step_id": step.step_id, "operation_ids": list(step.operation_ids),
                              "status": step.status})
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
    catalog_only: bool


def continues_two_period_fit(messages, tools, source):
    """Allow one matched tool batch between acknowledged deliveries of the same fit."""
    from .initial_plan_facts import two_by_two_did_request

    read_tools = {tool["tool_id"] for tool in tools if tool.get("side_effect") == "none"}
    end = len(messages)
    start = end
    while start and messages[start - 1].get("role") == "tool":
        start -= 1
    if not start or start == end or messages[start - 1].get("role") != "assistant":
        return False
    calls = messages[start - 1].get("tool_calls") or []
    if len(calls) != end - start:
        return False
    for call, result in zip(calls, messages[start:]):
        name = result.get("name")
        if (result.get(REQUEST_TOOL_OUT_OF_SCOPE) or call.get("tool_id") != name
                or not call.get("tool_call_id") or call["tool_call_id"] != result.get("tool_call_id")):
            return False
        args = call.get("arguments") or {}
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
        receipt = json.loads(result["content"])
        output = receipt["output"]
        plan = output["plan"]
        if receipt["ok"] is True and output["saved"] is True and plan["status"] == "draft":
            return {operation for step in plan["steps"] if step.get("status") == "pending"
                    for operation in step.get("operation_ids", []) if isinstance(operation, str)}
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    return None


def _edited_contract_operations(messages):
    """Only bridge adjacent single calls: contract inspection, then a saved draft."""
    if len(messages) < 4:
        return None
    for call, result, name in ((messages[-4], messages[-3], "inspect_operation_contract"),
                               (messages[-2], messages[-1], "update_plan")):
        calls = call.get("tool_calls") or []
        if (call.get("role") != "assistant" or not isinstance(calls, list) or len(calls) != 1
                or not isinstance(calls[0], dict) or calls[0].get("tool_id") != name
                or result.get("role") != "tool" or result.get("name") != name
                or calls[0].get("tool_call_id") != result.get("tool_call_id") or result.get(REQUEST_TOOL_OUT_OF_SCOPE)):
            return None
    return _saved_operations(messages[-1])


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
        return output
    properties = editable["properties"]
    steps = properties["steps"]
    try:
        registered = steps["items"]["properties"]["operation_id"]["enum"]
    except (KeyError, TypeError):
        return output
    if proposal.requested_step is not None:
        details = vocabulary.get("step_operations")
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
        included = set(members)
        exceptions = {"all_step_operation_ids_except": [name for name in registered if name not in included]}
        if ([name for name in registered if name in included] == members
                and len(_json(exceptions)) < len(_json(members))):
            vocabulary = {**vocabulary, "source": {**source, "declarable_by": exceptions}}
    return {**output, "contract": {**contract, "editable_schema": editable, "step_vocabulary": vocabulary}}


def inspected_proposal_fields(messages, tools, *, question=None):
    """Attach the offered operation's address fields to its compact inspection receipt."""
    inspected = []
    requested = {}
    for index in range(len(messages) - 1, -1, -1):
        msg = messages[index]
        if msg.get("role") == "assistant":
            for call in msg.get("tool_calls") or ():
                if (isinstance(call, dict) and call.get("tool_id") == "inspect_operation_contract"
                        and isinstance(call.get("arguments"), dict)):
                    requested[call.get("tool_call_id")] = call["arguments"]
            break
        if (msg.get("role") == "tool" and msg.get("name") == "inspect_operation_contract"
                and not msg.get(REQUEST_TOOL_OUT_OF_SCOPE)):
            inspected.append(index)
    pending = None
    if not inspected:
        pending = _edited_contract_operations(messages)
        if not pending:
            return messages
        inspected = [len(messages) - 3]
    proposals = [tool for tool in tools if tool.get("tool_id") == "run_operation"]
    if len(proposals) != 1:
        return messages
    proposal, = proposals
    catalog_only = "publication_schema" in proposal and not proposal.get("workflow_context")
    run_schema = proposal["publication_schema"] if catalog_only else proposal["input_schema"]
    branches = {}
    for branch in run_schema.get("oneOf", ()):
        fields = branch.get("properties", {})
        operation_id = fields.get("operation_id", {}).get("const")
        if operation_id:
            branches[operation_id] = branch if operation_id not in branches else None
    result = list(messages)
    for index in inspected:
        message = messages[index]
        try:
            receipt = json.loads(message["content"])
        except (ValueError, TypeError):
            continue
        output = receipt.get("output") if isinstance(receipt, dict) and receipt.get("ok") is True else None
        operation = output.get("operation") if isinstance(output, dict) else None
        if not isinstance(operation, dict) or not isinstance(operation.get("operation_id"), str):
            continue
        if pending is not None and operation["operation_id"] not in pending:
            continue
        lookup = requested.get(message.get("tool_call_id"), {})
        if catalog_only:
            from .progressive import bound_catalog

            if message.get(REQUEST_RESULT_REF) or not bound_catalog(lookup, output):
                continue
        branch = branches.get(operation["operation_id"])
        if not branch:
            continue
        fields = branch["properties"]
        if not fields or fields.get("operation_version", {}).get("const") not in (None, operation.get("operation_version")):
            continue
        address = {"operation_id": operation["operation_id"], "required": branch.get("required", [])}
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
            child = (name if isinstance(name, str) and name not in branches
                     and operation["operation_id"] == "operation.multi_step" else None)
            version = operation.get("operation_version")
            steps_sha256 = None
            if (pending is None and not message.get(REQUEST_RESULT_REF) and version
                    and (name == operation["operation_id"] or child is not None)
                    and fields.get("operation_version", {}).get("const") == lookup.get("operation_version", version) == version):
                steps_sha256 = _steps_digest(fields.get("changes"))
            result[index] = {**message, REQUEST_RESULT_REF: _InspectedProposal(
                message.get(REQUEST_RESULT_REF), address, names_2sls(question), steps_sha256, child, catalog_only)}
    return result


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def project_verified_research(content, payload):
    """Keep one readable result and its original artifact address in a guarded tool reply."""
    if not isinstance(payload, dict) or payload.get("ok") is not True or not isinstance(content, str):
        return content
    output = payload.get("output")
    if not isinstance(output, dict) or output.get("executed") is not True or not output.get("results"):
        return content
    try:
        step, = output["results"]
        if step["status"] != "completed" or not step.get("research"):
            return content
        artifact, = step["artifacts"]
        ref = artifact["evidence_ref"]
        value = artifact["result"]
        receipt = step["research"]
        address = step["read_with"]
        expected = [address["owner_run_id"] + ":" + artifact["artifact_id"]]
        if (output["operation"]["status"] != "completed" or ref["artifact_id"] != artifact["artifact_id"]
                or ref["operation_record_id"] != output["operation"]["record_id"]
                or ref["operation_record_id"] != address["operation_record_id"]
                or not re.fullmatch("[a-f0-9]{64}", ref["sha256"])
                or value["operation_id"] != step["operation_id"] or value.get("_omitted_item_count")
                or not isinstance(value["results"], list) or len(value["results"]) != 1
                or set(value["source_columns"]) != set(receipt["columns"])
                or not receipt["results"] or any(r["refs"] != expected for r in receipt["results"])):
            return content
        original = json.loads(content)
        if original != payload:
            return content
        result = original["output"]["results"][0]["artifacts"][0]["result"]
        del result["results"]
        result["results_omitted"] = 1
        result["read_with"] = "See research.results or inspect_operation_artifact with artifact_id."
        return _json(original)
    except (KeyError, TypeError, ValueError, AttributeError):
        return content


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
        selected = _selected(vocabulary, ("unknown_step_operation_ids",))
        steps = vocabulary.get("step_operations")
        if isinstance(steps, dict) and len(steps) <= 12:
            selected["step_operations"] = {}
            for operation, spec in steps.items():
                if isinstance(spec, dict):
                    step = _selected(spec, ("required", "optional", "field_enums"))
                    fields = spec.get("fields")
                    if isinstance(fields, dict):
                        step["fields"] = fields if len(_json(fields).encode()) <= 1024 else _selected(
                            fields, step["required"] if isinstance(step.get("required"), list) else ())
                    selected["step_operations"][operation] = step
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
        for key in ("iv_diagnostics", "coefficient_inference"):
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
        "guidance": "Complete schema for this source. For a matching intent use inspected_address.target as source. "
                    "Read only missing facts. Approval still applies.",
    })}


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
        return {"role": "system", "name": "workbench_fit_contract", "content": _json({
            "protocol_version": "fit-operation-contract/v1",
            "guidance": "Send only fit_ref and playbook to run_operation. Set playbook.id to playbook_id. "
                        "Bind the observed roles and levels in playbook (" + ", ".join(compact["required"]) + ").",
            "observations": {"playbook_id": playbook, "fit_ref": reference,
                             "inspected_address": fields["inspected_address"]}})}
    if "iv_workflow_fields" not in fields or "inspected_address" not in fields:
        return None
    return {"role": "system", "name": "workbench_fit_contract", "content": _json({
        "protocol_version": "fit-operation-contract/v1",
        "observations": {"operation_id": operation, "operation_version": output["operation"]["operation_version"],
                         "required": form["required"], "inspected_address": fields["inspected_address"],
                         "iv_workflow_fields": fields["iv_workflow_fields"]},
        "guidance": "For a requested fit with known column roles, submit run_operation for confirmation using this "
                    "inspected contract. Give each step a step_id. Bind only roles specified by the user.",
    })}


def _inspected_proposal_address(fields, output, *, requested_2sls):
    operation = fields["operation_id"]
    required_pins = set(fields["preconditions"]["required"])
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
    if (set(fields["target"]["required"]) != {"run_id", "node_ref"} or required_pins != pins
            or not isinstance(node, dict) or node.get("kind") not in allowed_nodes or node.get("id") != output.get("op_node_id")
            or not all(isinstance(output.get(key), str) and output[key] for key in {"owner_run_id", "op_node_id", *pins})):
        return fields
    return {**fields, "inspected_address": {
        "target": {"run_id": output["owner_run_id"], "node_ref": output["op_node_id"]},
        "preconditions": {key: output[key] for key in fields["preconditions"]["required"]}}}


def _bounded_workflow_fits(steps):
    """Keep complete small estimates only when the branch and registered artifact agree.

    What each fit's checks found travels on the outcome message's own line (read_fit_checks), so it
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


def _bounded_workflow_summaries(steps):
    from ..contracts.treatment_effects import inference_label

    summaries = []
    for step in steps or ():
        if not isinstance(step, dict):
            continue
        artifacts = step.get("artifacts")
        if not isinstance(artifacts, list):
            continue
        for item in artifacts:
            if not isinstance(item, dict):
                continue
            result = item.get("result")
            if not isinstance(result, dict):
                continue
            if (item.get("artifact_type") == "p7_analysis" and result.get("operation_id") == step.get("operation_id")
                    and (label := inference_label(result))):
                cells = {"inference": label, "method": result["result"]["method"]}
            elif (step.get("operation_id") == "statistical.explore" and item.get("artifact_type") == "statistical_exploration"
                  and result.get("operation") == "summarize" and "group_by" in result):
                if result.get("schema_version") != "statistical-exploration.v1":
                    return None
                cells = _summary_cells(result)
            else:
                continue
            ref = item.get("evidence_ref")
            scope = step.get("read_with")
            record_id = step.get("operation_record_id") or (scope.get("operation_record_id")
                                                            if isinstance(scope, dict) else None)
            if (step.get("status") != "completed" or not isinstance(step.get("step_id"), str)
                    or not isinstance(record_id, str) or not record_id
                    or not isinstance(ref, dict) or ref.get("operation_record_id") != record_id
                    or not isinstance(item.get("artifact_id"), str) or not item["artifact_id"]
                    or ref.get("artifact_id") != item["artifact_id"] or ref.get("artifact_type") != item["artifact_type"]
                    or not isinstance(ref.get("sha256"), str) or not re.fullmatch("[a-f0-9]{64}", ref["sha256"])):
                return None
            if not cells or len(summaries) >= 4:
                return None
            summaries.append({"step_id": step["step_id"],
                              "evidence_ref": _selected(ref, ("operation_record_id", "artifact_id", "sha256")),
                              **cells})
    return summaries if summaries and len(_json(summaries).encode()) <= 3072 else None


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
        first, _, _ = content.partition("\n")
        if len(first) > 450 or "status completed" not in first:
            return message
        summary["receipt"] = first
        if isinstance(reference, LocalOperationReference):
            fits = _bounded_workflow_fits(workflow_steps)
            fit_checks = read_fit_checks(content)
            summaries = _bounded_workflow_summaries(workflow_steps)
            if summaries:
                summary["workflow_summaries"] = summaries
            if fits:
                summary["workflow_fits"] = fits
            if fit_checks:
                summary["fit_checks"] = fit_checks
    elif message.get("role") == "tool":
        try:
            payload = json.loads(content)
        except ValueError:
            return message
        if not isinstance(payload, dict) or payload.get("ok") is not True or payload.get("error"):
            return message
        output = payload.get("output")
        if (not isinstance(output, dict) or output.get("error") or payload.get("bounded_recovery")
                or output.get("recovery") or output.get("status") in {
                    "failed", "partial", "refused", "denied", "needs_target_decision"}):
            return message
        if proposal is not None:
            if proposal.reference is None and tool_id == "inspect_operation_contract":
                output = _reuse_inspected_steps(output, proposal)
            if proposal.catalog_only:
                if output is payload["output"]:
                    return message
                return {**message, "content": _json({**payload, "output": output})}
            fields = _inspected_proposal_address(proposal.fields, output, requested_2sls=proposal.requested_2sls)
            if proposal.reference is None:
                return {**message, "content": _json({**payload, "output": {**output, "proposal_fields": fields}})}
        preview = _inspection_preview(output)
        if tool_id == "run_operation" and output.get("executed") is True:
            if summaries := _bounded_workflow_summaries(output.get("results")):
                preview["workflow_summaries"] = summaries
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
                selection = output.get("selection")
                if isinstance(selection, dict):
                    preview["selection"] = _selected(selection, (
                        "field", "status", "matched", "of", "non_scalar_or_missing", "values_omitted",
                    ))
                if "items_omitted_for_room" in (output.get("omitted_sections") or []):
                    preview["items_omitted_for_room"] = True
        if tool_id == "inspect_project_model_coefficients":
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
    return {**message, "content": compact} if len(compact) < len(content) else message
