"""Explain rejected workflow proposals using the registered step and current visible source."""
from __future__ import annotations

import json

from jsonschema import Draft202012Validator

from ..canonical import load_request_json
from ..contracts.workflow.contracts import with_field_defaults
from ..egress import INITIAL_PLAN_FACTS_PROTOCOL, INITIAL_PLAN_FACTS_SCHEMA
from .contract_help import workflow_step_hint
from .tool_feedback import MAX_VALIDATION_DETAIL_CHARS, MAX_VALIDATION_ERRORS
from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS


def explain_workflow_envelope(arguments, details, reader_schema):
    rejected = details[0].get("rejected_step_operation_id") if details else None
    if (not isinstance(arguments, dict) or arguments.get("operation_id") != "operation.multi_step"
            or not rejected and not any(d.get("path") in {"preconditions", "target"} for d in details)):
        return
    changes = arguments.get("changes")
    steps = changes.get("steps") if isinstance(changes, dict) else None
    limit = reader_schema.get("properties", {}).get("step_operation_ids", {}).get("maxItems", 0)
    if not isinstance(steps, list) or not 0 < len(steps) <= limit:
        return
    named = []
    for step in steps:
        op = step.get("operation_id") if isinstance(step, dict) else None
        if not isinstance(op, str) or op not in WORKFLOW_STEP_SPEC_CONTRACTS:
            return
        named.append(op)
    hint = {
        "tool_id": "inspect_operation_contract",
        "arguments_patch": {"operation_id": "operation.multi_step", "step_operation_ids": list(dict.fromkeys(named))},
        "message": "Inspect the selected source using run_id, node_id and active_head_run_id. "
                   "Use its inspected_address and step vocabulary. Clarify an ambiguous source before resubmitting.",
    }
    if not rejected and len(json.dumps({**details[0], "retry_hint": hint})) <= MAX_VALIDATION_DETAIL_CHARS:
        details[0]["retry_hint"] = hint
    for index, (step, op) in enumerate(zip(steps, named)):
        if len(details) >= MAX_VALIDATION_ERRORS:
            break
        spec = step.get("spec")
        if not isinstance(spec, dict) or rejected and op != rejected:
            continue
        contract = WORKFLOW_STEP_SPEC_CONTRACTS[op]
        missing = contract.missing_fields(with_field_defaults(contract, spec))
        unknown = [] if rejected else sorted(set(spec) - contract.allowed - {"source", "source_artifact_fingerprint"})
        if missing or unknown:
            issue = {"path": f"changes.steps.{index}.spec", "constraint": "workflow_step_fields",
                     "message": f"Use the registered {op} step specification.",
                     "missing_fields": missing}
            if not rejected:
                issue["unexpected_fields"] = unknown
            if len(json.dumps(issue)) < MAX_VALIDATION_DETAIL_CHARS:
                details.append(issue)


def _add_step_field_help(detail, operation_id):
    """Include complete sentences or declared choices within the existing refusal budget."""
    contract = WORKFLOW_STEP_SPEC_CONTRACTS[operation_id]
    fields = {}
    for name in dict.fromkeys((*contract.required, *contract.fields)):
        choices = contract.field_enums.get(name)
        if choices:
            explanation = list(choices)
        else:
            description = contract.fields.get(name, "")
            first, _, rest = description.partition(". ")
            explanation = f"{first}. {rest.partition('. ')[0]}" if len(first) < 24 and rest else first
            if not explanation:
                continue
        proposed = {**fields, name: explanation}
        if len(json.dumps({**detail, "step_field_help": proposed})) <= MAX_VALIDATION_DETAIL_CHARS:
            fields = proposed
    if fields:
        detail["step_field_help"] = fields


def project_contract_retry(messages, tools):
    """Complete the last refusal's read address only from the same turn's egress-filtered source."""
    if len(messages) < 3 or messages[-1].get("role") != "tool":
        return messages
    reply, caller = messages[-1], messages[-2]
    if caller.get("role") != "assistant":
        return messages
    try:
        reader = "inspect_operation_contract"
        call, = [c["function"] for c in caller.get("tool_calls", ()) if c["id"] == reply["tool_call_id"]]
        if call["name"] not in (reader, "run_operation"):
            return messages
        feedback = json.loads(reply["content"])
        detail = feedback["error_details"][0]
        recovery = feedback.get("bounded_recovery")
        args = load_request_json(call["arguments"])
        reading = call["name"] == reader
        if reading:
            if (feedback.get("ok") is not False or feedback["error"] != "invalid_tool_arguments"
                    or recovery or detail.get("constraint") != "required"):
                return messages
            steps = args.get("step_operation_ids", [])
            if not isinstance(steps, list) or any(step not in WORKFLOW_STEP_SPEC_CONTRACTS for step in steps):
                return messages
            if (not args.get("operation_id") and not steps or
                    steps and ("research_capability" in args or args.get("operation_id", "operation.multi_step") != "operation.multi_step")):
                return messages
            hint = {"tool_id": reader, "arguments_patch": {"operation_id": "operation.multi_step", **args}}
            target = {k: args[k] for k in ("run_id", "node_id") if k in args}
            preconditions = args
        else:
            if feedback["error"] == "OperationValidationError" and not (isinstance(recovery, dict)
                                                                        and recovery.get("exhausted") is not False):
                hint = workflow_step_hint(detail.get("rejected_step_operation_id"))
            elif feedback["error"] == "invalid_tool_arguments" and not recovery:
                hint = detail.get("retry_hint")
            else:
                return messages
            if (not hint or hint.get("tool_id") != reader
                    or hint["arguments_patch"].get("operation_id") != "operation.multi_step"):
                return messages
            target = args["target"]
            if set(target) == {"source"}:
                target = target["source"]
            preconditions = args["preconditions"]
        sources = []
        for earlier in reversed(messages[:-2]):
            if earlier.get("role") == "user" or earlier.get("name") in {"workbench_agent_focus", "workbench_operation_result"}:
                break
            if earlier.get("role") == "system" and earlier.get("name") == "workbench_data_prefetch":
                context = json.loads(earlier["content"])["context"]
                facts = context["observations"]
                if (context["protocol_version"] != INITIAL_PLAN_FACTS_PROTOCOL or "refit_read_scope" in facts
                        or facts.get("schema") != INITIAL_PLAN_FACTS_SCHEMA):
                    return messages
                sources.append(facts["source"])
        if len(sources) != 1:
            return messages
        source = sources[0]
        owner, node = source["run_id"], source["node_ref"]
        if (not isinstance(owner, str) or not owner or not isinstance(node, str) or not node
                or set(target) - {"run_id", "node_ref", "node_id", "artifact_id"}
                or target.get("run_id", owner if reading else None) != owner or target.get("artifact_id", source["artifact_id"]) != source["artifact_id"]
                or not reading and not any(k in target for k in ("node_ref", "node_id"))
                or any(target[k] != node for k in ("node_ref", "node_id") if k in target)
                or preconditions.get("active_head_run_id", owner) != owner):
            return messages
        hint["arguments"] = {**hint["arguments_patch"], "run_id": owner, "node_id": node,
                             "active_head_run_id": owner}
        if reading:
            schema, = [t["function"]["parameters"] for t in tools if t["function"]["name"] == reader]
            if not schema or not Draft202012Validator(schema).is_valid(hint["arguments"]):
                return messages
            del hint["arguments_patch"]
        detail["retry_hint"] = hint
        if len(json.dumps(detail)) > MAX_VALIDATION_DETAIL_CHARS:
            return messages
        if feedback["error"] == "OperationValidationError":
            _add_step_field_help(detail, detail["rejected_step_operation_id"])
        return [*messages[:-1], {**reply, "content": json.dumps(feedback, ensure_ascii=False, separators=(",", ":"))}]
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
        return messages
