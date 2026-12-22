"""Bounded discovery and focused workflow instructions for an opt-in Ask chain."""

from __future__ import annotations

import json
from dataclasses import replace

from ..egress import OutcomeText, REQUEST_RESULT_REF, REQUEST_TOOL_OUT_OF_SCOPE
from .compaction import SUMMARY_NAME, UNVERIFIED_SUMMARY_NAME
from .protocol import (
    CHAIN_AGENT_PROTOCOL, MAIN_AGENT_PROTOCOL, CONTINUATION_NOTE, DISCOVERY_PROTOCOL, _ARTIFACT_READERS, _OPERATION_FORMS, step_publication,
)
from .request_details import DETAIL_TOOL, STATE_NAME, ReviewResultReference, inspection_form, latest_tool_batch, successful_output


PROFILE = "research-discovery/v5"
SWITCH = "WORKBENCH_AGENT_PROGRESSIVE"


def progressive_disclosure() -> bool:
    """Progressive disclosure, off by default, keeps its intent-first discovery and every proposal form."""
    import os

    return os.environ.get(SWITCH) == "1"

_REQUIRED = frozenset({DETAIL_TOOL, "inspect_data_schema", "inspect_operation_contract", "run_operation"})
_FOLLOW_UP = frozenset({"inspect_data_schema", "list_project_datasets", "show_dataset_rows", "calculate"})
STARTER = _REQUIRED | _FOLLOW_UP | {
    "inspect_node_context", "inspect_analysis_completion", "inspect_design_advisories",
    "inspect_result_summary", "update_plan",
}
_INTENT_FIELDS = frozenset({"source", "intent"})
_WORKFLOW = "operation.multi_step"
_REFERENCE = frozenset({"request_ref"})
_PLAN = frozenset({"plan_step_id"})
_FIT = frozenset({"fit_ref", "playbook"})
_SELECTOR_FIELDS = _INTENT_FIELDS | _REFERENCE | _PLAN | _FIT | {"proposal_ref"}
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


def _complete_catalog(args, output):
    """Match the current registry index to a joint read on the requested source."""
    if (args.get("operation_id") != _WORKFLOW or args.get("include_data_schema") is not True
            or args.get("step_operation_ids") or "research_capability" in args):
        return False
    try:
        vocabulary = output["contract"]["step_vocabulary"]
        index = vocabulary["step_index"]
        names = step_publication().names
        return (bool(vocabulary.get("how_to_get_specs"))
                and isinstance(index, list) and len(index) == len(names) > 0
                and {row.partition(": ")[0] for row in index if ": " in row} == names)
    except (KeyError, TypeError, AttributeError):
        return False


def _inspected_form(call, reply, catalog=None):
    """Only project a shorter form beside the complete reply to this exact inspection."""
    if reply.get(REQUEST_TOOL_OUT_OF_SCOPE) or reply.get(REQUEST_RESULT_REF):
        return False
    try:
        if (call["tool_id"] != "inspect_operation_contract" or call["tool_id"] != reply["name"]
                or not call["tool_call_id"] or call["tool_call_id"] != reply["tool_call_id"]):
            return False
        args = catalog.read_arguments(call) if catalog is not None else call["arguments"]
        output = successful_output(reply)
        form = inspection_form(args, output)
        if form == "catalog" and not _complete_catalog(args, output):
            return False
        return form
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _proposal_forms(mode):
    if mode == "workflow":
        return {_INTENT_FIELDS, _WORKFLOW, _PLAN, _REFERENCE}
    if mode == "fit":
        return {_INTENT_FIELDS, _FIT}
    if mode == "reference":
        return {_INTENT_FIELDS, _REFERENCE}
    return {_INTENT_FIELDS}


def _proposal_tool(tool, forms, mode, constraints):
    if mode == "expanded":
        return {**tool, "description": tool["description"] + "\n" + _OPERATION_FORMS + constraints}
    schema = tool["input_schema"]
    if schema.get("additionalProperties") is not False:
        return None
    workflow = mode == "workflow"
    required = _proposal_forms(mode)
    branches = [b for key, b in forms.items() if key in required and b]
    fields = {k for branch in branches for k in branch["properties"]}
    properties = {k: v for k, v in schema["properties"].items() if k in fields}
    if len(branches) != len(required) or properties.keys() != fields or not _INTENT_FIELDS <= fields:
        return None
    description = "Only source + intent until the system enables workflow forms. Normal approval applies."
    if workflow:
        if _WORKFLOW not in properties.get("operation_id", {}).get("enum", ()):
            return None
        properties["operation_id"] = {**properties["operation_id"], "enum": [_WORKFLOW]}
        description = "Use source + intent or one inspected workflow form. Normal approval applies."
    elif mode == "fit":
        description = "Use fit_ref with playbook for this inspected fit, or source with intent. Normal approval applies."
    elif mode == "reference":
        description = "Use source + intent or a server-issued request_ref alone. Normal approval applies."
    return {**tool, "input_schema": {**schema, "oneOf": branches, "properties": properties},
            "workflow_context": constraints if workflow else "", "description": description}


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
        schema = tool["input_schema"]
        if "plan_step_id" in schema.get("properties", {}):
            fields = dict(schema["properties"])
            del fields["plan_step_id"]
            form = {**schema, "properties": fields,
                    "oneOf": [b for b in schema["oneOf"] if b.get("required") != ["plan_step_id"]]}
            tools[i] = {**tool, "input_schema": form}
    return replace(request, tools=tools)


def _run_tool(tools):
    proposals = [tool for tool in tools if tool.get("tool_id") == "run_operation"]
    return proposals[0] if len(proposals) == 1 else None


def publish_workflow_forms(messages, tools):
    """Project inspection receipts and the preview from the same offered branches."""
    from .request_projection import inspected_proposal_fields
    from .toolsets import proposal_branches, workflow_step_preview

    operation = _run_tool(tools)
    if operation is None:
        return messages, tools
    schema = operation.get("input_schema") or {}
    branches = proposal_branches(schema)
    if any(isinstance(key, str) for key in branches):
        messages = inspected_proposal_fields(messages, schema, branches)
    projected = workflow_step_preview(operation, branches)
    if projected is not operation:
        tools = [projected if t is operation else t for t in tools]
    constraints = operation.get("workflow_context") if _WORKFLOW not in branches or branches[_WORKFLOW] else None
    if constraints:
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
    return messages, tools


def _batch_mode(history, catalog=None):
    batch = latest_tool_batch(history, len(history) - (2 if _answer_correction(history) else 0))
    if not batch:
        return False
    previous, pairs = batch
    forms = set()
    for call, reply in pairs:
        if call["tool_id"] == "inspect_operation_contract":
            form = _inspected_form(call, reply, catalog)
            if not form:
                return False
            forms.add(form)
        elif call["tool_id"] == "inspect_analysis_completion":
            from .operation_request_refs import valid_request_ref

            offers = successful_output(reply).get("operation_requests")
            if isinstance(offers, list) and any(isinstance(offer, dict) and valid_request_ref(offer.get("request_ref"))
                                                for offer in offers):
                forms.add("reference")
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
    if "steps" in forms:
        return "workflow"
    if "reference" in forms:
        return "reference"
    prior = previous.get("discovery", False)
    return True if forms or prior in ("reference", "fit") else prior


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
            content = message.get("content")
            return isinstance(content, OutcomeText) and content.section and content.section.kind == "research"
    return False


def discovery_request(request, step, *, plan=None, verified_followup=False, recovery_followup=False,
                      completed_result=False, inline_results=False, catalog=None, trace=None):
    """Offer a stable base and only the forms needed for the current decision."""
    reasons = [] if trace is None else trace
    reasons.clear()

    def full(reason):
        reasons.append(reason)
        tools = catalog.select() if catalog is not None else request.tools
        return replace(request, tools=tools), False

    if request.full_workflow_protocol:
        return full("requested_protocol")
    history = [m for m in request.messages if m.get("role") != "system"]
    fresh = step == 0 and history and history[-1].get("role") == "user"
    recovery = bool(fresh and recovery_followup and not plan and _batch_mode(history[:-1], catalog))
    ordinary = (fresh and len(history) > 1 and history[-1].get("content") != CONTINUATION_NOTE
                and not history[-1].get("name") and history[-2].get("role") == "assistant"
                and not history[-2].get("tool_calls"))
    followup = recovery or fresh and verified_followup or ordinary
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
        mode = _batch_mode(history, catalog) if step else (followup or len(history) == 1 and history[0].get("role") == "user")
    if plan and step and mode and history[-1].get("name") == "update_plan":
        saved = successful_output(history[-1])
        recorded = saved.get("plan")
        if (saved.get("saved") is True and isinstance(recorded, dict)
                and recorded.get("plan_id") == plan.plan_id and recorded.get("version") == plan.version
                and "run_operation" in (saved.get("next_actions") or ())):
            mode = "expanded"
    plan_review = (plan and plan.status in {"draft", "approved"} and not request.expanded_tool_schemas
                   and (mode == "expanded" or (not mode or ordinary) and len(history) > 1
                        and history[-1].get("role") == "user")
                   and any(s.status in {"pending", "awaiting"} for s in plan.steps))
    protocols, fit, delegated = [], None, False
    for i, message in enumerate(request.messages):
        if message.get("role") != "system":
            continue
        if message.get("name") == "workbench_fit_contract":
            from .request_projection import FitContract

            if fit or not isinstance(message, FitContract):
                return full("unverified_fit_context")
            fit = "fit" if message.fit_ref else "workflow"
        if message.get("name") == "workbench_research_steps":
            from .request_projection import approved_research_step_addresses

            if (delegated or not ordinary or not plan or any(s.status != "done" for s in plan.steps)
                    or message != approved_research_step_addresses(plan)):
                return full("required_context")
            delegated = True
        if (not ordinary and message.get("name") in {SUMMARY_NAME, UNVERIFIED_SUMMARY_NAME}
                or message.get("name") == "workbench_initial_plan"
                or message.get("name") == STATE_NAME and not (followup or resume or plan_review or step and mode)):
            return full("required_context")
        if message.get("name") in {"workbench_agent_protocol", "workbench_global_agent_protocol"}:
            protocols.append(i)
    if not mode and not request.expanded_tool_schemas and not plan_review and not fit:
        return full("unresolved_history")
    if len(protocols) != 1:
        return full("ambiguous_protocol")
    index = protocols[0]
    original = request.messages[index]
    text = original.get("content", "")
    publication = step_publication()
    project = original["name"] == "workbench_global_agent_protocol"
    workflow = MAIN_AGENT_PROTOCOL if project else CHAIN_AGENT_PROTOCOL.replace("{step_vocabulary}", publication.vocabulary)
    if not isinstance(text, str) or not text.startswith(workflow):
        return full("stale_protocol")
    from .tools import ToolCatalog

    available = catalog if catalog is not None else ToolCatalog.explicit(request.tools)
    names = available.names
    if (not _REQUIRED <= names or not request.expanded_tool_schemas <= names
            or delegated and "delegate_plan_step" not in names):
        return full("incomplete_catalog")
    standalone = mode == "standalone"
    if standalone or plan_review or "run_operation" in request.expanded_tool_schemas:
        mode = "expanded"
    elif fit:
        mode = fit
    elif ordinary and plan and any(s.proposal_ref and s.status == "done" for s in plan.steps):
        mode = "reference"
    elif mode == "expanded" or not mode:
        mode = True
    from .toolsets import proposal_branches

    missing = set()

    def active_form(run):
        forms = proposal_branches(run["input_schema"])
        if workflow := forms.get(_WORKFLOW):
            steps = workflow["properties"]["changes"]["properties"]["steps"]
            missing.update(publication.names.difference(steps["items"]["properties"]["operation_id"]["enum"]))
        return _proposal_tool(run, forms, mode, publication.constraints)

    proposal = available.project("run_operation", active_form)
    if proposal is None:
        return full("unsupported_forms")
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS

    active = names & (_READERS | {"inspect_diagnostics", "check_model_claims", "save_report_version"}) if plan_review else set()
    starter = STARTER
    if project:
        starter = (starter - {"inspect_design_advisories", "inspect_result_summary"}) | {
            "inspect_project_dataset_schema", "inspect_project_model_coefficients",
        }
    if delegated:
        starter = (starter - {"show_dataset_rows"}) | {"delegate_plan_step"}
    intro = (_EXPLANATION + " model.<family> choices: " + ", ".join(sorted(MODEL_FAMILY_CONTRACTS))
             + ". Additional tools: " + ", ".join(sorted(names - starter)) + ".")
    if missing:
        intro += " Registered outside this request's step enum, inspect before use: " + ", ".join(sorted(missing))
    common = text + "\n" + intro if project else DISCOVERY_PROTOCOL.replace("{step_vocabulary}", intro) + text[len(workflow):]
    reasons.append("followup" if ordinary else "starter")
    for condition, reason in ((delegated, "completed_delegation"), (plan_review, "open_plan"), (standalone, "inspected_operation"),
                              (mode == "reference", "operation_reference"), (mode == "workflow", "workflow"),
                              (request.expanded_tool_schemas, "requested_tools"), (resume, "completed_result"),
                              (recovery, "recovery"), (fit or verified_followup, "verified_fit")):
        if condition:
            reasons.append(reason)
    selected = request.expanded_tool_schemas | active
    guide = _ARTIFACT_READERS
    if standalone or not inline_results and (resume or step and any(m.get("name") == STATE_NAME for m in request.messages)):
        selected |= names & _READERS
        reasons.append("result_readers")
    elif recovery or inline_results and (resume or step) and _research_continuation(request.messages, end):
        selected |= names & _RESULT_READERS
        reasons.append("artifact_readers")
        if selected <= _RESULT_READERS:
            guide = ("Status alone is not evidence. If egress_withheld, explain the sharing limit and stop retries. "
                     "Otherwise use the summary or read an emitted artifact_id for missing details.")
    selected -= starter
    tools = available.select(starter - {"run_operation"})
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
    from .toolsets import proposal_branches

    tool = _run_tool(tools)
    if not tool:
        return None
    forms = proposal_branches(tool["input_schema"])
    if not _proposal_tool(tool, forms, "workflow", ""):
        return None
    branch = forms[_WORKFLOW]
    fields = branch["properties"]
    if (arguments.keys() - conflicts <= fields.keys()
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


def offered_call(call, offered, *, discovery, plan_reference=True):
    name = call.get("tool_id")
    if name not in offered:
        return False
    if name != "run_operation":
        return True
    args = call.get("arguments")
    if not plan_reference and isinstance(args, dict) and args.keys() == _PLAN:
        return False
    if not discovery or discovery == "expanded":
        return True
    if not isinstance(args, dict):
        return False
    forms = _proposal_forms(discovery)
    return (frozenset(args) in forms or _WORKFLOW in forms and args.get("operation_id") == _WORKFLOW
            and not args.keys() & _SELECTOR_FIELDS)
