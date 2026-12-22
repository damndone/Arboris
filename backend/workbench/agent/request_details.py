"""Read-only selection of request declarations and immutable branch receipts."""
from __future__ import annotations

import hashlib
import json

from ..canonical import load_request_json
from ..egress import REQUEST_RESULT_REF, REQUEST_TOOL_OUT_OF_SCOPE, project_guarded_reference
from ..services.model_evidence import registered_fit_artifact
from .bounds import head
from .session import EntryRef, JsonlSessionRepository
from .tools import COORDINATE_SYNONYMS, ToolDefinition, ToolVisibleError

DETAIL_TOOL = "inspect_request_details"
MIN_RESULT_CHARS = 1500
STATE_NAME = "workbench_operation_result"
VERBATIM_TOOLS = {"inspect_diagnostics", "inspect_design_advisories"}


class FitReceipt(dict):
    """Server projection of one registered fit before recipient policy is applied."""


class ResultReference(str):
    """A request-local address issued by the session reader."""


@project_guarded_reference.register(ResultReference)
def summarize_reference(reference, message, **options):
    from .request_projection import summarize_guarded

    return summarize_guarded(message, reference, **options)


class LocalOperationReference(ResultReference):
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
            if name == STATE_NAME:
                from .compaction import model_custom_content

                content = model_custom_content(payload)
                if (entry.session_id == session_id and isinstance(content, str)
                        and result_reference(project_scope, session_id, entry_id, name, content) != reference):
                    content = model_custom_content(payload, project_result=True)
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


def latest_tool_batch(messages, end):
    """Pair one completed batch, without joining replies across turns or ambiguous call ids."""
    start = end
    while start and messages[start - 1].get("role") == "tool":
        start -= 1
    if not start or start == end or messages[start - 1].get("role") != "assistant":
        return None
    previous = messages[start - 1]
    calls = previous.get("tool_calls")
    if not isinstance(calls, list) or len(calls) != end - start:
        return None
    pairs = list(zip(calls, messages[start:end]))
    seen = set()
    for call, reply in pairs:
        if not isinstance(call, dict):
            return None
        key = call.get("tool_call_id")
        if (not isinstance(key, str) or not key or key in seen or key != reply.get("tool_call_id")
                or not call.get("tool_id") or call["tool_id"] != reply.get("name")
                or reply.get(REQUEST_TOOL_OUT_OF_SCOPE)):
            return None
        seen.add(key)
    return previous, pairs


def _same_inspection(args, output):
    try:
        address = output["inspected_address"]
        target = address["target"]
        run, node = target["run_id"], target["node_ref"]
        if not run or not node or output.get("owner_run_id", run) != run or output.get("op_node_id", node) != node:
            return False
        aliases = {node}
        if digest := output.get("node_hash"):
            aliases.update((digest, f"{digest}::{node}"))
        pins = address.get("preconditions", {})
        head = pins.get("active_head_run_id", output.get("active_head_run_id"))
        if any(pin in output and output[pin] != value for pin, value in pins.items()):
            return False
        run_keys, node_keys = (args.keys() & group for group in COORDINATE_SYNONYMS)
        return (bool(run_keys and node_keys) and all(args[key] == run for key in run_keys)
                and all(args[key] in aliases for key in node_keys)
                and args.get("active_head_run_id", head) == head
                and output["operation"].get("operation_version") == args.get("operation_version", "v1"))
    except (KeyError, TypeError, AttributeError):
        return False


def inspection_form(args, output):
    """Resolve a complete, source-bound contract before offering any of its fields."""
    try:
        contract = output["contract"]
        if not (isinstance(args.get("operation_id"), str) and args["operation_id"] and _same_inspection(args, output)
                and not output.get("truncated_sections") and not output.get("omitted_sections")
                and (not args.get("include_data_schema") or output["data_schema"]["available"] is True)):
            return False
        operation = output["operation"]
        if operation["operation_id"] != "operation.multi_step":
            if operation["operation_id"] == args["operation_id"] and contract["editable_schema"]:
                return "standalone"
            return False
        if contract["contract_owner"] != "operation_registry" or contract["op_type"] != "operation.multi_step":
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
        if args["operation_id"] != "operation.multi_step":
            requested = [args["operation_id"], *requested]
        vocabulary = contract["step_vocabulary"]
        if not requested:
            return "catalog"
        specs = vocabulary["step_operations"]
        if unknown := vocabulary.get("unknown_step_operation_ids"):
            hint = output.get("compose", {})
            roles = hint.get("goal_bindings", {})
            if (hint.get("design") == "compose" and set(requested) == roles.keys() == specs.keys() | set(unknown)
                    and all(roles[name].get("step_operation_id") for name in unknown)):
                return "compose"
            return False
        if (set(requested) == specs.keys()
                and all("fields" in spec and "required" in spec for spec in specs.values())):
            return "steps"
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def successful_receipt(message):
    """Only complete successes can enable forms, replace declarations or be summarized."""
    try:
        payload = load_request_json(message["content"])
    except (KeyError, TypeError, ValueError, RecursionError):
        return None
    if (not isinstance(payload, dict) or payload.get("ok") is not True
            or payload.get("error") or payload.get("bounded_recovery")):
        return None
    output = payload.get("output")
    if (isinstance(output, dict) and not output.get("error") and not output.get("recovery")
            and output.get("status") not in ("failed", "partial", "refused", "denied", "needs_target_decision")):
        return payload


def successful_output(message):
    if not message.get(REQUEST_RESULT_REF) and (receipt := successful_receipt(message)):
        return receipt["output"]
    return {}


def requested_details(messages, catalog=None):
    """Only receipt selections survive a new question. Tool and protocol disclosure is per decision."""
    selected_tools, references, protocol = set(), set(), False
    new_question = bool(messages and messages[-1].get("role") == "user")
    batch = latest_tool_batch(messages, len(messages) - new_question)
    if batch:
        for call, reply in batch[1]:
            if call["tool_id"] != DETAIL_TOOL:
                continue
            args = catalog.read_arguments(call) if catalog is not None else call.get("arguments")
            if not isinstance(args, dict):
                continue
            output = successful_output(reply)
            if (not output or output.get("protocol", False) is not args.get("protocol", False)
                    or any(not isinstance(output.get(key, []), list) or output.get(key, []) != args.get(key, [])
                           for key in ("references", "tools"))):
                continue
            references.update(v for v in output.get("references", []) if isinstance(v, str))
            if not new_question:
                selected_tools.update(v for v in output.get("tools", []) if isinstance(v, str))
                protocol = protocol or output.get("protocol") is True
    return selected_tools, references, protocol


def registered_workflow_models(step):
    """Only compact workflow estimates backed by the corresponding registered model branches."""
    estimates = step.get("model_estimates")
    branches = step.get("model_branches")
    if (step.get("status") != "completed" or not isinstance(estimates, dict)
            or not isinstance(branches, list) or not isinstance(estimates.get("models"), list)
            or not estimates["models"] or estimates.get("runs_not_shown") != []):
        return None
    selected = {(b["run_id"], b["model_id"]) for b in branches if isinstance(b, dict)
                and all(isinstance(b.get(key), str) and b[key] for key in ("run_id", "model_id"))}
    if step.get("model_branches_omitted") or len(selected) != len(branches):
        return None
    for model in estimates["models"]:
        if not isinstance(model, dict):
            return None
        run, model_id = model.get("run_id"), model.get("model_id")
        rows = model.get("coefficients")
        if (not isinstance(run, str) or not run or not isinstance(model_id, str) or not model_id
                or (run, model_id) not in selected
                or not isinstance(rows, list) or len(rows) > 8
                or registered_fit_artifact(model, run, model_id) is None):
            return None
        selected.remove((run, model_id))
    return None if selected else estimates["models"]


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
        if (name and name not in VERBATIM_TOOLS and isinstance(content, str) and index < unseen_from
                and (len(content) >= MIN_RESULT_CHARS or entry_id in snapshot.confirmed_fits and name == STATE_NAME
                     and getattr(content, "section", None) is None)):
            reference = ResultReference(result_reference(project_scope, session_id, entry_id, name, content))
            if reference in requested:
                missing.discard(reference)
            elif entry_id in snapshot.confirmed_fits and name == STATE_NAME:
                receipt = FitReceipt(snapshot.confirmed_fits[entry_id], result_ref=reference)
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
