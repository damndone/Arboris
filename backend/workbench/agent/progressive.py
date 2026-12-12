"""Bounded discovery and focused workflow instructions for an opt-in Ask chain."""

from __future__ import annotations

import json
from dataclasses import replace

from ..egress import REQUEST_RESULT_REF, REQUEST_TOOL_OUT_OF_SCOPE
from .compaction import SUMMARY_NAME, UNVERIFIED_SUMMARY_NAME
from .protocol import CHAIN_AGENT_PROTOCOL, CONTINUATION_NOTE, DISCOVERY_PROTOCOL, step_publication
from .request_details import DETAIL_TOOL, STATE_NAME


PROFILE = "research-discovery/v2"
_REQUIRED = frozenset({DETAIL_TOOL, "inspect_data_schema", "inspect_operation_contract", "run_operation"})
_FOLLOW_UP = frozenset({"inspect_data_schema", "list_project_datasets", "show_dataset_rows", "calculate"})
STARTER = _REQUIRED | _FOLLOW_UP | {
    "inspect_node_context", "inspect_analysis_completion", "inspect_design_advisories",
    "inspect_result_summary", "update_plan",
}
_INTENT_FIELDS = frozenset({"source", "intent"})
_EXPLANATION = (
    "Discovery stage. Only the supplied tool forms are active. Use run_operation with only source and intent "
    "for a matching design and inspected bindings. A next_actions list offers options, not approval or evidence. "
    "For other goals inspect operation.multi_step with research_capability for design=compose. "
    "Use its schema for bindings. Optional from lists earlier goal numbers starting at 1. "
    "For known steps use inspect_operation_contract with step_operation_ids and include_data_schema=true if needed. "
    "This also restores all tools next turn. For the full catalog use inspect_request_details(protocol=true). "
    "Never guess or call a deferred form in the same batch."
)


def _inspected_form(assistant, reply):
    """Only project a shorter form beside the complete reply to this exact inspection."""
    if reply.get(REQUEST_TOOL_OUT_OF_SCOPE) or reply.get(REQUEST_RESULT_REF):
        return False
    try:
        call, = assistant["tool_calls"]
        if (call["tool_id"] != "inspect_operation_contract" or call["tool_id"] != reply["name"]
                or not call["tool_call_id"] or call["tool_call_id"] != reply["tool_call_id"]):
            return False
        args = call["arguments"]
        result = json.loads(reply["content"])
        output = result["output"]
        contract = output["contract"]
        if not (result["ok"] is True and output["inspected_address"]
                and contract["contract_owner"] == "operation_registry"
                and contract["op_type"] == args["operation_id"] == output["operation"]["operation_id"]
                and not output.get("truncated_sections") and not output.get("omitted_sections")
                and (not args.get("include_data_schema") or output["data_schema"]["available"] is True)):
            return False
        if "research_capability" in args:
            info = output["research_capability"]
            if (args["operation_id"] == "operation.multi_step" and args["research_capability"] == info["id"]
                    and "properties" in info["schema"] and "required" in info["schema"]):
                return "compose"
            return False
        requested = args["step_operation_ids"]
        vocabulary = contract["step_vocabulary"]
        specs = vocabulary["step_operations"]
        if (not vocabulary.get("unknown_step_operation_ids") and isinstance(requested, list)
                and requested and set(requested) == specs.keys()
                and all("fields" in spec and "required" in spec for spec in specs.values())):
            return "steps"
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _intent_tool(tool):
    schema = tool["input_schema"]
    branches = [branch for branch in schema.get("oneOf", ()) if set(branch.get("required", ())) == _INTENT_FIELDS]
    properties = {k: v for k, v in schema.get("properties", {}).items() if k in _INTENT_FIELDS}
    if len(branches) != 1 or properties.keys() != _INTENT_FIELDS or schema.get("additionalProperties") is not False:
        return None
    return {**tool, "input_schema": {**schema, "oneOf": branches, "properties": properties},
            "description": "Submit one matching design with explicit roles and inspected source. "
                           "Use the dataset node for source.node_ref. Normal approval applies."}


def discovery_request(request, step, *, verified_followup=False, completed_result=False):
    """Return the request and whether dispatch is restricted to the starter forms."""
    full = request, False
    if step > 2 or request.expanded_tool_schemas or request.full_workflow_protocol:
        return full
    history = [m for m in request.messages if m.get("role") != "system"]
    roles = [m.get("role") for m in history]
    followup = verified_followup and step == 0 and roles and roles[-1] == "user"
    resume = (completed_result and step == 0 and len(request.messages) >= 2
              and request.messages[-1].get("role") == "user"
              and request.messages[-1].get("content") == CONTINUATION_NOTE
              and request.messages[-2].get("name") == STATE_NAME and not request.messages[-2].get(REQUEST_RESULT_REF))
    if not (followup or resume) and roles != ["user"] + ["assistant", "tool"] * step:
        return full
    if (step == 2 and history[2].get("name") not in _FOLLOW_UP | {DETAIL_TOOL}
            and _inspected_form(history[1], history[2]) != "compose"):
        return full
    inspected = _inspected_form(history[-2], history[-1]) if step > 0 else None
    focused = resume or inspected == "steps"
    if not focused and inspected != "compose" and (step > 1 or step and history[-1].get("name") not in _FOLLOW_UP):
        return full
    protocols = []
    for i, message in enumerate(request.messages):
        if message.get("role") != "system":
            continue
        if (message.get("name") in {SUMMARY_NAME, UNVERIFIED_SUMMARY_NAME, "workbench_fit_contract",
                                    "workbench_research_steps", "workbench_initial_plan"}
                or message.get("name") == STATE_NAME and not (followup or resume)):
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
    names = {t["tool_id"] for t in request.tools}
    if not _REQUIRED <= names:
        return full
    if focused:
        instructions = (
            "All supplied tools and proposal forms are active. Use only visible, verified step specifications. "
            "For missing steps use inspect_operation_contract(step_operation_ids=[...]). "
            "For the complete catalog use inspect_request_details(protocol=true). Step IDs: "
            + publication.names + ".\n" + publication.constraints
        )
        return _replace_instructions(request, index, workflow, CHAIN_AGENT_PROTOCOL, instructions, request.tools), False
    tools = []
    for tool in request.tools:
        if tool["tool_id"] not in STARTER:
            continue
        if tool["tool_id"] == "run_operation":
            tool = _intent_tool(tool)
            if tool is None:
                return full
        tools.append(tool)
    deferred = ", ".join(sorted(names - STARTER))
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS

    intro = (_EXPLANATION + " model.<family> choices: " + ", ".join(sorted(MODEL_FAMILY_CONTRACTS))
             + ". Step IDs for step_operation_ids: " + publication.names + ".")
    if deferred:
        intro += " Deferred tools: " + deferred + "."
    return _replace_instructions(request, index, workflow, DISCOVERY_PROTOCOL, intro, tools), True


def _replace_instructions(request, index, workflow, template, intro, tools):
    messages = list(request.messages)
    original = messages[index]
    messages[index] = {**original, "content": template.replace("{step_vocabulary}", intro)
                       + original["content"][len(workflow):]}
    return replace(request, messages=messages, tools=tools)


def offered_call(call, offered, *, discovery):
    name = call.get("tool_id")
    if name not in offered or discovery and name not in STARTER:
        return False
    arguments = call.get("arguments")
    return not discovery or name != "run_operation" or isinstance(arguments, dict) and arguments.keys() == _INTENT_FIELDS
