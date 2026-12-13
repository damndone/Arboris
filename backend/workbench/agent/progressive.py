"""Bounded discovery and focused workflow instructions for an opt-in Ask chain."""

from __future__ import annotations

import json
from dataclasses import replace

from ..egress import REQUEST_RESULT_REF, REQUEST_TOOL_OUT_OF_SCOPE, RESEARCH_RESULTS_LINE
from .compaction import SUMMARY_NAME, UNVERIFIED_SUMMARY_NAME
from .protocol import (
    CHAIN_AGENT_PROTOCOL, CONTINUATION_NOTE, DISCOVERY_PROTOCOL, _ARTIFACT_READERS, _OPERATION_FORMS, step_publication,
)
from .request_details import DETAIL_TOOL, STATE_NAME, ReviewResultReference


PROFILE = "research-discovery/v5"
_REQUIRED = frozenset({DETAIL_TOOL, "inspect_data_schema", "inspect_operation_contract", "run_operation"})
_FOLLOW_UP = frozenset({"inspect_data_schema", "list_project_datasets", "show_dataset_rows", "calculate"})
STARTER = _REQUIRED | _FOLLOW_UP | {
    "inspect_node_context", "inspect_analysis_completion", "inspect_design_advisories",
    "inspect_result_summary", "update_plan",
}
_INTENT_FIELDS = frozenset({"source", "intent"})
_WORKFLOW = "operation.multi_step"
_RESULT_READERS = frozenset({"inspect_completed_operations", "inspect_operation_artifact"})
_READERS = _RESULT_READERS | {
    "inspect_project_model_coefficients",
    "inspect_artifact_preview", "inspect_notebook_workflow_results", "inspect_statistical_evidence",
}
_EXPLANATION = (
    "Prefer run_operation(source=inspected_address.target,intent=...) with distinct columns. "
    "For custom steps use intent={design:'compose',goals:[{capability:ID,bindings:{...}}]}. "
    "Group a transform and its consumers in ONE plan step and proposal. Bind from:[producer number] "
    "(1-based) beside bindings. depends_on alone never selects a sample. "
    "Inspect operation.multi_step with research_capability=ID and include_data_schema=true "
    "or step_operation_ids together for direct workflows. Use the steps enum when available. "
    "For absent tools including result readers call inspect_request_details(tools=[...]) "
    "or protocol=true and wait for the next request."
)


def bound_catalog(args, output):
    """Match the current registry index to a joint read on the requested source."""
    if (args.get("operation_id") != _WORKFLOW or args.get("include_data_schema") is not True
            or args.get("step_operation_ids") or "research_capability" in args):
        return False
    try:
        target = output["inspected_address"]["target"]
        vocabulary = output["contract"]["step_vocabulary"]
        index = vocabulary["step_index"]
        names = step_publication().names
        return (output["data_schema"]["available"] is True and target["run_id"] == args["run_id"]
                and target["node_ref"] == args["node_id"] and bool(vocabulary.get("how_to_get_specs"))
                and isinstance(index, list) and len(index) == len(names) > 0
                and {row.partition(": ")[0] for row in index if ": " in row} == names)
    except (KeyError, TypeError, AttributeError):
        return False


def _inspected_form(call, reply):
    """Only project a shorter form beside the complete reply to this exact inspection."""
    if reply.get(REQUEST_TOOL_OUT_OF_SCOPE) or reply.get(REQUEST_RESULT_REF):
        return False
    try:
        if (call["tool_id"] != "inspect_operation_contract" or call["tool_id"] != reply["name"]
                or not call["tool_call_id"] or call["tool_call_id"] != reply["tool_call_id"]):
            return False
        args = call["arguments"]
        result = json.loads(reply["content"])
        output = result["output"]
        contract = output["contract"]
        if not (result["ok"] is True and output["inspected_address"]
                and not output.get("truncated_sections") and not output.get("omitted_sections")
                and (not args.get("include_data_schema") or output["data_schema"]["available"] is True)):
            return False
        operation = output["operation"]
        if operation["operation_id"] != _WORKFLOW:
            if (operation["operation_id"] == args["operation_id"] and contract["editable_schema"]
                    and operation["operation_version"] == args.get("operation_version", "v1")):
                return "standalone"
            return False
        if contract["contract_owner"] != "operation_registry" or contract["op_type"] != _WORKFLOW:
            return False
        if "research_capability" in args:
            info = output["research_capability"]
            if (args["operation_id"] == "operation.multi_step" and args["research_capability"] == info["id"]
                    and "properties" in info["schema"] and "required" in info["schema"]):
                return "compose"
            return False
        requested = args.get("step_operation_ids", [])
        if not isinstance(requested, list):
            return False
        if args["operation_id"] != _WORKFLOW:
            requested = [args["operation_id"], *requested]
        vocabulary = contract["step_vocabulary"]
        if not requested:
            return "catalog" if bound_catalog(args, output) else False
        specs = vocabulary["step_operations"]
        if unknown := vocabulary.get("unknown_step_operation_ids"):
            hint = output.get("compose", {})
            roles = hint.get("goal_bindings", {})
            if (hint.get("design") == "compose" and set(requested) == roles.keys() == specs.keys() | set(unknown)
                    and all(roles[name].get("step_operation_id") for name in unknown)):
                return "compose"
            return False
        if (requested and set(requested) == specs.keys()
                and all("fields" in spec and "required" in spec for spec in specs.values())):
            return "steps"
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _proposal_tool(tool, mode, constraints):
    if mode == "expanded":
        return {**tool, "description": tool["description"] + "\n" + _OPERATION_FORMS + constraints}
    schema = tool["input_schema"]
    fields = set(_INTENT_FIELDS)
    branches = [b for b in schema.get("oneOf", ()) if set(b.get("required", ())) == _INTENT_FIELDS]
    if len(branches) != 1 or schema.get("additionalProperties") is not False:
        return None
    intent = {**schema, "oneOf": list(branches),
              "properties": {k: v for k, v in schema["properties"].items() if k in fields}}
    for branch in schema["oneOf"]:
        props = branch.get("properties", {})
        if (props.get("operation_id", {}).get("const") == _WORKFLOW
                or branch.get("required") in (["plan_step_id"], ["request_ref"])):
            fields.update(props)
            branches.append(branch)
    properties = {k: v for k, v in schema["properties"].items() if k in fields}
    if (len(branches) != 4 or properties.keys() != fields or intent["properties"].keys() != _INTENT_FIELDS
            or _WORKFLOW not in properties.get("operation_id", {}).get("enum", ())):
        return None
    properties["operation_id"] = {**properties["operation_id"], "enum": [_WORKFLOW]}
    workflow = {**schema, "oneOf": branches, "properties": properties}
    return {**tool, "input_schema": workflow if mode == "workflow" else intent,
            "publication_schema": workflow,
            "workflow_context": constraints if mode == "workflow" else "",
            "description": "Only source + intent until the system enables workflow forms. Normal approval applies."}


def _answer_correction(messages, index=None):
    index = len(messages) - 1 if index is None else index
    if (index < 2 or messages[index].get("role") != "user"
            or messages[index - 1].get("role") != "assistant" or messages[index - 1].get("tool_calls")):
        return False
    from .core_parts.finish import ANSWER_CHECKS

    check = messages[index].get("name")
    return check in ANSWER_CHECKS and isinstance(messages[index - 1].get(check), dict)


def plan_forms(request, plan):
    """Keep the inspection catalog local while a new plan needs a proposal."""
    if plan is None or any(s.proposal_ref and s.status in {"pending", "awaiting"} for s in plan.steps):
        return request
    tools = list(request.tools)
    for i, tool in enumerate(tools):
        if tool["tool_id"] != "run_operation":
            continue
        if "publication_schema" in tool and not tool["workflow_context"]:
            tools[i] = {**tool, "publish_intent_only": True}
            continue
        schema = tool["input_schema"]
        if "plan_step_id" in schema.get("properties", {}):
            fields = dict(schema["properties"])
            del fields["plan_step_id"]
            form = {**schema, "properties": fields,
                    "oneOf": [b for b in schema["oneOf"] if b.get("required") != ["plan_step_id"]]}
            tools[i] = {**tool, "input_schema": form}
            if "publication_schema" in tool:
                tools[i]["publication_schema"] = form
    return replace(request, tools=tools)


def publish_workflow_forms(messages, tools):
    """Publish the scoped vocabulary after inspection address projection."""
    proposal = next((t for t in tools if t.get("tool_id") == "run_operation" and "publication_schema" in t), None)
    if proposal is None or proposal.get("publish_intent_only"):
        return messages, tools
    published = {**proposal, "input_schema": proposal["publication_schema"]}
    if constraints := proposal["workflow_context"]:
        note = {"role": "system", "name": "workbench_workflow_forms",
                "content": "Workflow forms enabled. Use inspected_address and verified specifications. "
                           "Use a prepared reference alone when available.\n" + constraints}
        index = len(messages)
        for i in range(index - 1, -1, -1):
            message = messages[i]
            if message.get("role") == "user":
                if _answer_correction(messages, i):
                    index = i - 1
                    continue
                index = i
                if message.get("content") != CONTINUATION_NOTE:
                    break
            if message.get("role") == "assistant" and message.get("tool_calls") and message.get("discovery") != "workflow":
                index = i
                break
        messages = [*messages[:index], note, *messages[index:]]
    return messages, [published if t is proposal else t for t in tools]


def _batch_mode(history):
    end = len(history) - (3 if _answer_correction(history) else 1)
    after = end + 1
    while end >= 0 and history[end].get("role") == "tool":
        end -= 1
    if end < 0 or history[end].get("role") != "assistant":
        return False
    previous = history[end]
    calls = previous.get("tool_calls") or ()
    replies = history[end + 1:after]
    if not calls or len(calls) != len(replies):
        return False
    forms = set()
    for call, reply in zip(calls, replies):
        if (not isinstance(call, dict) or not call.get("tool_call_id")
                or call["tool_call_id"] != reply.get("tool_call_id")
                or call.get("tool_id") != reply.get("name") or reply.get(REQUEST_TOOL_OUT_OF_SCOPE)):
            return False
        if call["tool_id"] == "inspect_operation_contract":
            form = _inspected_form(call, reply)
            if not form:
                return False
            forms.add(form)
        elif (call["tool_id"] == "run_operation" and previous.get("discovery")
              and isinstance(call.get("arguments"), dict) and call["arguments"].keys() == _INTENT_FIELDS
              and not reply.get(REQUEST_RESULT_REF)):
            try:
                result = json.loads(reply["content"])
            except (KeyError, TypeError, ValueError):
                return False
            if isinstance(result, dict) and result.get("ok") is False and result.get("error") == "OperationValidationError":
                forms.add("steps")
    if "standalone" in forms:
        return "standalone" if len(forms) == 1 else False
    if forms:
        return "workflow" if "steps" in forms else True
    return previous.get("discovery", False)


def _continued_workflow(history):
    """Keep the workflow form when the last proposal used it and the server confirmed the result."""
    for message in reversed(history[:-1]):
        if message.get("role") == "user":
            break
        if message.get("role") == "assistant" and message.get("tool_calls"):
            return any(call.get("tool_id") == "run_operation" and isinstance(call.get("arguments"), dict)
                       and (call["arguments"].get("operation_id") == _WORKFLOW
                            or call["arguments"].keys() in ({"plan_step_id"}, {"request_ref"}))
                       for call in message["tool_calls"] if isinstance(call, dict))
    return False


def _research_continuation(messages, end):
    for i in range(end - 1, -1, -1):
        message = messages[i]
        if message.get("role") == "user" and message.get("name") != "workbench_continuation":
            break
        if message.get("role") == "system" and message.get("name") == STATE_NAME:
            return "\n" + RESEARCH_RESULTS_LINE in (message.get("content") or "")
    return False


def discovery_request(request, step, *, plan=None, verified_followup=False, recovery_followup=False,
                      completed_result=False, inline_results=False):
    """Offer a stable base and only the forms needed for the current decision."""
    full = request, False
    if request.full_workflow_protocol:
        return full
    history = [m for m in request.messages if m.get("role") != "system"]
    fresh = step == 0 and history and history[-1].get("role") == "user"
    recovery = bool(fresh and recovery_followup and not plan and _batch_mode(history[:-1]))
    followup = recovery or fresh and verified_followup
    reviewing = completed_result and step == 1 and _answer_correction(request.messages)
    end = len(request.messages) - (2 if reviewing else 0)
    reference = request.messages[end - 2].get(REQUEST_RESULT_REF) if end >= 2 else None
    resume = (completed_result and (step == 0 or reviewing) and end >= 2
              and request.messages[end - 1].get("role") == "user"
              and request.messages[end - 1].get("content") == CONTINUATION_NOTE
              and request.messages[end - 2].get("name") == STATE_NAME
              and (not reference or reviewing and isinstance(reference, ReviewResultReference)))
    if resume:
        mode = "workflow" if _continued_workflow(history[:-2] if reviewing else history) else True
    else:
        mode = _batch_mode(history) if step else (followup or len(history) == 1 and history[0].get("role") == "user")
    plan_review = (plan and plan.status in {"draft", "approved"} and not request.expanded_tool_schemas
                   and (mode == "expanded" or not mode and len(history) > 1
                        and history[-1].get("role") == "user")
                   and any(s.status in {"pending", "awaiting"} for s in plan.steps))
    if not mode and not request.expanded_tool_schemas and not plan_review:
        return full
    protocols = []
    for i, message in enumerate(request.messages):
        if message.get("role") != "system":
            continue
        if (message.get("name") in {SUMMARY_NAME, UNVERIFIED_SUMMARY_NAME, "workbench_fit_contract",
                                    "workbench_research_steps", "workbench_initial_plan"}
                or message.get("name") == STATE_NAME and not (followup or resume or plan_review or step and mode)):
            return full
        if message.get("name") == "workbench_agent_protocol":
            protocols.append(i)
    if len(protocols) != 1:
        return full
    index = protocols[0]
    original = request.messages[index]
    text = original.get("content", "")
    publication = step_publication()
    workflow = CHAIN_AGENT_PROTOCOL.replace("{step_vocabulary}", publication.vocabulary)
    if not isinstance(text, str) or not text.startswith(workflow):
        return full
    available = {t["tool_id"]: t for t in request.tools}
    names = available.keys()
    if not _REQUIRED <= names or not request.expanded_tool_schemas <= names:
        return full
    standalone = mode == "standalone"
    if standalone or plan_review or "run_operation" in request.expanded_tool_schemas:
        mode = "expanded"
    elif mode == "expanded" or not mode:
        mode = True
    proposal = _proposal_tool(available["run_operation"], mode, publication.constraints)
    if proposal is None:
        return full
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS

    active = names & (_READERS | {"inspect_diagnostics", "check_model_claims", "save_report_version"}) if plan_review else set()
    intro = (_EXPLANATION + " model.<family> choices: " + ", ".join(sorted(MODEL_FAMILY_CONTRACTS))
             + ". Additional tools: " + ", ".join(sorted(names - STARTER)) + ".")
    schema = proposal.get("publication_schema", proposal["input_schema"])
    for branch in schema["oneOf"]:
        props = branch["properties"]
        if props.get("operation_id", {}).get("const") == _WORKFLOW:
            steps = props["changes"]["properties"]["steps"]
            published = steps["items"]["properties"]["operation_id"]["enum"]
            if missing := publication.names.difference(published):
                intro += " Registered outside this request's step enum, inspect before use: " + ", ".join(sorted(missing))
            break
    common = DISCOVERY_PROTOCOL.replace("{step_vocabulary}", intro) + text[len(workflow):]
    selected = (request.expanded_tool_schemas - STARTER) | active
    guide = _ARTIFACT_READERS
    if standalone or not inline_results and (resume or step and any(m.get("name") == STATE_NAME for m in request.messages)):
        selected |= names & _READERS
    elif recovery or inline_results and (resume or step) and _research_continuation(request.messages, end):
        selected |= names & _RESULT_READERS
        if selected <= _RESULT_READERS:
            guide = ("Status alone is not evidence. If egress_withheld, explain the sharing limit and stop retries. "
                     "Otherwise use the summary or read an emitted artifact_id for missing details.")
    tools = [t for name, t in available.items() if name in STARTER and name != "run_operation"]
    tools.append(proposal)
    readers = sorted(selected & _READERS)
    for name in readers + sorted(selected - _READERS):
        tool = available[name]
        if readers and name == readers[0]:
            tool = {**tool, "description": tool.get("description", "") + "\n" + guide}
        tools.append(tool)
    messages = list(request.messages)
    messages[index] = {**original, "content": common}
    return replace(request, messages=messages, tools=tools), mode


def workflow_form_conflict(arguments, tools, scope):
    """Explain a mixture of two enabled forms without dispatching or choosing one."""
    if (not isinstance(arguments, dict) or arguments.get("operation_id") != _WORKFLOW
            or "changes" not in arguments or not (conflicts := arguments.keys() & _INTENT_FIELDS)
            or "allowed_operations" in scope and _WORKFLOW not in (scope["allowed_operations"] or ())):
        return None
    tool = next((t for t in tools if t["tool_id"] == "run_operation"), None)
    if not tool or not (proposal := _proposal_tool(tool, "workflow", "")):
        return None
    for branch in proposal["input_schema"]["oneOf"]:
        fields = branch.get("properties", {})
        if (fields.get("operation_id", {}).get("const") == _WORKFLOW
                and arguments.keys() - conflicts <= fields.keys()
                and ("operation_version" not in arguments
                     or arguments["operation_version"] == fields.get("operation_version", {}).get("const"))):
            return {
                "path": "<root>", "constraint": "oneOf",
                "message": "Nothing ran. Submit source and intent alone, or remove both for a direct workflow. "
                           "For the workflow copy target and preconditions from the same inspected_address.",
                "unexpected_fields": sorted(conflicts),
                "missing_fields": [key for key in branch["required"] if key not in arguments],
            }
    return None


def offered_call(call, offered, *, discovery):
    name = call.get("tool_id")
    if name not in offered:
        return False
    if not discovery or name != "run_operation" or discovery == "expanded":
        return True
    args = call.get("arguments")
    if not isinstance(args, dict):
        return False
    if args.keys() == _INTENT_FIELDS:
        return True
    if discovery != "workflow":
        return False
    if args.keys() in ({"plan_step_id"}, {"request_ref"}):
        return True
    return args.get("operation_id") == _WORKFLOW and not args.keys() & {
        "fit_ref", "playbook", "source", "intent", "plan_step_id", "request_ref",
    }
