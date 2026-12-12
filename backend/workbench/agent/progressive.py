"""Bounded discovery for the opening decisions of an opt-in Ask chain."""

from __future__ import annotations

from dataclasses import replace
from functools import lru_cache

from .compaction import SUMMARY_NAME, UNVERIFIED_SUMMARY_NAME
from .protocol import CHAIN_AGENT_PROTOCOL, step_vocabulary_lines
from .request_details import DETAIL_TOOL
from .workflow_contracts import workflow_step_operations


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
    "For other methods request inspect_operation_contract with known steps and include_data_schema if needed. "
    "To discover any other method or tool use inspect_request_details(protocol=true). Both lookups restore the "
    "full registered workflow and tools on the next request. Never guess or call a deferred form in the same batch."
)


@lru_cache(maxsize=1)
def _registered_workflow():
    """Cache only the process-wide static declaration. A different recorded protocol stays verbatim."""
    return (CHAIN_AGENT_PROTOCOL.replace("{step_vocabulary}", step_vocabulary_lines()),
            ", ".join(workflow_step_operations()))


def _intent_tool(tool):
    schema = tool["input_schema"]
    branches = [branch for branch in schema.get("oneOf", ()) if set(branch.get("required", ())) == _INTENT_FIELDS]
    properties = {k: v for k, v in schema.get("properties", {}).items() if k in _INTENT_FIELDS}
    if len(branches) != 1 or properties.keys() != _INTENT_FIELDS or schema.get("additionalProperties") is not False:
        return None
    return {**tool, "input_schema": {**schema, "oneOf": branches, "properties": properties},
            "description": "Submit one matching design with explicit roles and inspected source. "
                           "Use the dataset node for source.node_ref. Normal approval applies."}


def discovery_request(request, step):
    """Expand after a contract, explicit discovery, a proposal, a batch, or any previous conversation."""
    if step > 1 or request.expanded_tool_schemas or request.full_workflow_protocol:
        return request
    history = [m for m in request.messages if m.get("role") != "system"]
    roles = [m.get("role") for m in history]
    if step == 0:
        if roles != ["user"]:
            return request
    elif roles != ["user", "assistant", "tool"] or history[-1].get("name") not in _FOLLOW_UP:
        return request
    protocols = []
    for i, message in enumerate(request.messages):
        if message.get("role") != "system":
            continue
        if message.get("name") in {SUMMARY_NAME, UNVERIFIED_SUMMARY_NAME, "workbench_fit_contract",
                                  "workbench_operation_result", "workbench_research_steps", "workbench_initial_plan"}:
            return request
        if message.get("name") == "workbench_agent_protocol":
            protocols.append(i)
    if len(protocols) != 1:
        return request
    index = protocols[0]
    original = request.messages[index]
    text = original.get("content", "")
    workflow, step_ids = _registered_workflow()
    if not isinstance(text, str) or not text.startswith(workflow):
        return request
    names = {t["tool_id"] for t in request.tools}
    if not _REQUIRED <= names:
        return request
    tools = []
    for tool in request.tools:
        if tool["tool_id"] not in STARTER:
            continue
        if tool["tool_id"] == "run_operation":
            tool = _intent_tool(tool)
            if tool is None:
                return request
        tools.append(tool)
    deferred = ", ".join(sorted(names - STARTER))
    intro = _EXPLANATION + " Step IDs for step_operation_ids: " + step_ids + "."
    if deferred:
        intro += " Deferred tools: " + deferred + "."
    messages = list(request.messages)
    messages[index] = {**original, "content": CHAIN_AGENT_PROTOCOL.replace("{step_vocabulary}", intro)
                       + text[len(workflow):]}
    return replace(request, messages=messages, tools=tools)


def offered_call(call, offered, *, discovery):
    name = call.get("tool_id")
    if name not in offered or discovery and name not in STARTER:
        return False
    arguments = call.get("arguments")
    return not discovery or name != "run_operation" or isinstance(arguments, dict) and arguments.keys() == _INTENT_FIELDS
