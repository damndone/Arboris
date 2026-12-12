"""Read-only selection of request declarations and immutable branch receipts."""
from __future__ import annotations

import hashlib
import json

from ..egress import REQUEST_RESULT_REF, REQUEST_TOOL_OUT_OF_SCOPE
from .bounds import head
from .session import EntryRef, JsonlSessionRepository
from .tools import ToolDefinition, ToolVisibleError

DETAIL_TOOL = "inspect_request_details"
MIN_RESULT_CHARS = 1500
STATE_NAME = "workbench_operation_result"
VERBATIM_TOOLS = {"inspect_diagnostics", "inspect_design_advisories"}


class LocalOperationReference(str):
    """A result_ref for a confirmation recorded in this session."""


class ReviewResultReference(LocalOperationReference):
    """Retain the confirmed workflow only if egress authorizes the steps again."""


def result_reference(project_scope, session_id, entry_id, source_name, content):
    digest = hashlib.sha256()
    for part in (project_scope, session_id, entry_id, source_name, content):
        data = part.encode("utf-8")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return f"{entry_id}.{digest.hexdigest()}"


def source_name(message, offered):
    name = message.get("name")
    if message.get("role") == "tool" and name in offered and name != DETAIL_TOOL:
        if name == "inspect_operation_contract" and "inspect_data_schema" not in offered:
            try:
                output = json.loads(message["content"]).get("output")
            except (AttributeError, KeyError, TypeError, ValueError):
                return None
            if isinstance(output, dict) and "data_schema" in output:
                return None
        return name
    if message.get("role") == "system" and name == STATE_NAME:
        return name
    return None


def original_tool_call(repository, entry):
    """Use the producer on this ancestry, never the output's self-declared tool name."""
    call_id = entry.payload.get("tool_call_id")
    ref = entry.parent_ref
    while ref is not None:
        parent = repository.get_entry(ref)
        if parent.entry_type == "message":
            if parent.payload.get("role") == "user":
                return None
            if parent.payload.get("role") == "assistant":
                matching = [c for c in parent.payload.get("tool_calls") or ()
                            if isinstance(c, dict) and c.get("tool_call_id") == call_id]
                return matching[0].get("tool_id") if len(matching) == 1 else None
        ref = parent.parent_ref
    return None


def resolve_references(repository, session_id, references, offered):
    """Read only the selected payloads, after checking membership in this branch."""
    if not references:
        return {}
    project_scope = str(repository.root.resolve())
    entries = {e.entry_id: e for e in repository.get_branch(session_id, payload_entry_types=frozenset())
               if e.entry_type in {"message", "custom_message"}}
    resolved = {}
    for reference in references:
        entry_id = reference.partition(".")[0]
        header = entries.get(entry_id)
        if header is not None:
            entry = repository.get_entry(EntryRef(header.session_id, entry_id))
            payload = entry.payload
            role = "system" if entry.entry_type == "custom_message" and payload.get("audience") == "model" else payload.get("role")
            name = source_name({**payload, "role": role}, offered)
            if role == "tool" and original_tool_call(repository, entry) != name:
                name = None
            content = payload.get("content")
            if name and isinstance(content, str) and result_reference(project_scope, session_id, entry_id, name, content) == reference:
                resolved[reference] = {"role": role, "name": name, "content": content}
                continue
        raise ToolVisibleError("This receipt is unavailable in the current conversation and tool scope.")
    return resolved


def request_details_tool(project, session_id, scope):
    def select(arguments, context):
        if context.session_id != session_id:
            raise ToolVisibleError("This request belongs to another conversation.")
        offered = set(context.metadata.get("request_tool_names", ()))
        tools = arguments.get("tools", [])
        references = arguments.get("references", [])
        protocol = arguments.get("protocol", False)
        discoverable = context.metadata.get("discoverable_tool_names", offered)
        if not (tools or references or protocol) or not set(tools) <= set(discoverable):
            raise ToolVisibleError("Select a tool offered in this request or a result_ref from this conversation.")
        if references:
            repository = JsonlSessionRepository(project / "workbench", create=False)
            resolve_references(repository, session_id, references, offered)
        return {"tools": tools, "references": references, "protocol": protocol}

    return ToolDefinition(tool_id="inspect_request_details", version="v1", side_effect="none", scope_requirements=scope,
        description=("Expand full tool declarations (tools), workflow instructions (protocol=true), or earlier receipt references "
                     "in the next request. Batch independent lookups. This reads history and never runs an operation."),
        input_schema={"type": "object", "additionalProperties": False, "properties": {
            "protocol": {"type": "boolean"},
            "tools": {"type": "array", "maxItems": 4, "items": {"type": "string", "maxLength": 128}},
            "references": {"type": "array", "maxItems": 4, "items": {"type": "string", "maxLength": 200}},
        }}, handler=select)


def requested_details(messages):
    """The latest assistant tool batch may request expansion for the next decision."""
    selected_tools, references, receipts = set(), set(), {}
    protocol = False
    for message in reversed(messages):
        if message.get("role") == "tool" and message.get("name") == DETAIL_TOOL:
            receipts[message.get("tool_call_id")] = message
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or ():
                receipt = receipts.get(call.get("tool_call_id"))
                if call.get("tool_id") != DETAIL_TOOL or not receipt:
                    continue
                try:
                    result = json.loads(receipt["content"])
                except (ValueError, TypeError):
                    continue
                if isinstance(result, dict) and result.get("ok") is True and isinstance(result.get("output"), dict):
                    output = result["output"]
                    for key, selected in (("tools", selected_tools), ("references", references)):
                        values = output.get(key, [])
                        if isinstance(values, list):
                            selected.update(value for value in values if isinstance(value, str))
                    protocol = protocol or output.get("protocol") is True
            break
    return selected_tools, references, protocol


def registered_fit_artifact(model, run_id, model_id):
    ref = model.get("evidence_ref")
    if (isinstance(ref, dict) and ref.get("binding_status") == "registered"
            and ref.get("run_id") == run_id and ref.get("model_id") == model_id
            and isinstance(ref.get("artifact_id"), str) and ref["artifact_id"]
            and ref.get("completion_ref") == {"run_id": run_id, "artifact_id": ref["artifact_id"]}):
        return ref["artifact_id"]
    return None


def registered_workflow_models(step):
    """Only compact workflow estimates backed by the corresponding registered model branches."""
    estimates = step.get("model_estimates")
    branches = step.get("model_branches")
    if (step.get("status") != "completed" or not isinstance(estimates, dict)
            or not isinstance(branches, list) or not isinstance(estimates.get("models"), list)
            or not estimates["models"] or estimates.get("runs_not_shown") != []):
        return None
    for model in estimates["models"]:
        if not isinstance(model, dict):
            return None
        run, model_id = model.get("run_id"), model.get("model_id")
        rows = model.get("coefficients")
        if (not isinstance(run, str) or not run or not isinstance(model_id, str) or not model_id
                or not any(isinstance(b, dict) and b.get("run_id") == run and b.get("model_id") == model_id
                           for b in branches)
                or not isinstance(rows, list) or len(rows) > 8
                or registered_fit_artifact(model, run, model_id) is None):
            return None
    return estimates["models"]


def confirmed_fit_preview(facts):
    """Address a produced model from its recorded outcome, before request egress filtering."""
    if not isinstance(facts, dict) or facts.get("status") != "completed" or facts.get("error"):
        return {}
    head_run, owner = facts.get("conversation_head_run_id"), facts.get("produced_run_id")
    nodes = facts.get("model_nodes")
    if not (isinstance(head_run, str) and head_run and isinstance(owner, str) and owner
            and isinstance(nodes, dict) and nodes):
        return {}
    models = {key: {"op_node_id": key} for key in nodes
              if isinstance(key, str) and key.startswith("model:")}
    if not models:
        return {}
    estimates = facts.get("model_estimates")
    if isinstance(estimates, dict) and isinstance(estimates.get("models"), list):
        for model in estimates["models"]:
            if not isinstance(model, dict) or model.get("run_id") != owner:
                continue
            model_id = model.get("model_id")
            node = models.get(f"model:{model_id}")
            artifact = registered_fit_artifact(model, owner, model_id)
            if node is not None and artifact is not None:
                node["artifact_id"] = artifact
    shown, more = head(models.values(), 8)
    result = {"status": "completed", "proposal_id": facts.get("proposal_id"),
              "operation_id": facts.get("operation_id"),
              "read_scope_at_confirmation": {"active_head_run_id": head_run, "owner_run_id": owner},
              "models": shown}
    if more:
        result["additional_model_nodes"] = more
    delivery = facts.get("delivery")
    if (isinstance(delivery, dict) and isinstance(delivery.get("missing"), list) and delivery["missing"]
            and all(isinstance(item, str) for item in delivery["missing"][:8])):
        result["delivery"] = {"status": delivery.get("status"), "missing": delivery["missing"][:8]}
        if len(delivery["missing"]) > 8:
            result["delivery"]["additional_missing"] = len(delivery["missing"]) - 8
    return result


def first_unseen_result(messages):
    """Results after the model's last reply have not been read by it yet, so they go in full; only results it
    has already answered are shortened to a reference it can open again."""
    return next((i for i in range(len(messages), 0, -1) if messages[i - 1].get("role") == "assistant"), 0)


def request_messages(snapshot, repository, session_id, offered, requested):
    project_scope = str(repository.root.resolve())
    messages = []
    missing = set(requested)
    producers = {}
    unseen_from = first_unseen_result(snapshot.messages)
    for index, (entry_id, message) in enumerate(zip(snapshot.source_entry_ids, snapshot.messages)):
        content = message.get("content")
        role = message.get("role")
        if role == "assistant" and message.get("tool_calls"):
            producers = {c.get("tool_call_id"): c.get("tool_id") for c in message["tool_calls"] if isinstance(c, dict)}
        name = source_name(message, offered)
        if role == "tool" and ((name is None and message.get("name") != DETAIL_TOOL)
                               or message.get("name") not in offered
                               or producers.get(message.get("tool_call_id")) != message.get("name")):
            messages.append({**message, REQUEST_TOOL_OUT_OF_SCOPE: True})
            continue
        if (name and name not in VERBATIM_TOOLS and isinstance(content, str) and len(content) >= MIN_RESULT_CHARS
                and index < unseen_from):
            reference = result_reference(project_scope, session_id, entry_id, name, content)
            if reference in requested:
                missing.discard(reference)
            elif entry_id in snapshot.confirmed_fits and name == STATE_NAME:
                receipt = {**snapshot.confirmed_fits[entry_id], "result_ref": reference}
                compact = json.dumps(receipt, ensure_ascii=False, separators=(",", ":"))
                if len(compact.encode()) < len(content.encode()):
                    message = {**message, REQUEST_RESULT_REF: receipt}
            else:
                if name == STATE_NAME and entry_id in snapshot.local_operation_results:
                    kind = ReviewResultReference if entry_id == snapshot.review_result_id else LocalOperationReference
                    reference = kind(reference)
                message = {**message, REQUEST_RESULT_REF: reference}
        messages.append(message)
    messages.extend(snapshot.messages[len(messages):])
    if missing:
        try:
            earlier = resolve_references(repository, session_id, sorted(missing), offered)
        except ToolVisibleError:
            return messages
        for reference, message in earlier.items():
            if message["role"] == "tool":
                call_id = "recalled_" + reference.partition(".")[0]
                messages.append({"role": "assistant", "content": "Historical receipt retrieved by reference. Original arguments are omitted. No action ran again.",
                                 "tool_calls": [{"tool_call_id": call_id, "tool_id": message["name"], "arguments": {}}]})
                message = {**message, "tool_call_id": call_id}
            messages.append(message)
    return messages
