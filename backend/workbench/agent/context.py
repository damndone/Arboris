"""Deterministic context construction for model requests."""

from __future__ import annotations

from ..services.operation_presentation import RESULT_READS, result_runs

import hashlib
import json
from dataclasses import dataclass, field, replace
from itertools import islice
from typing import Any

from ..egress import SUMMARY_SCOPE
from .compaction import (
    SUMMARY_NAME, UNVERIFIED_SUMMARY_NAME, is_standing, latest_compaction, live_start, model_custom_content,
    conversation_message,
)
from .delivery_gap import delivery_gap
from .prefetch_design import PREFETCH_NAMES
from .session import JsonlSessionRepository, SessionTreeEntry


@dataclass(frozen=True)
class CustomAgentMessage:
    """A durable message that can be projected into model context."""

    content: str
    audience: str = "model"
    name: str = "workbench"
    metadata: dict[str, Any] | None = None

    def to_entry_payload(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "audience": self.audience,
            "name": self.name,
            "metadata": dict(self.metadata or {}),
        }


@dataclass(frozen=True)
class ContextSnapshot:
    messages: list[dict[str, Any]]
    fingerprint: str
    source_entry_ids: list[str]
    confirmed_fits: dict[str, dict[str, Any]] = field(default_factory=dict)
    local_operation_results: frozenset[str] = frozenset()
    continuing_completed_result: bool = False
    inline_results: bool = False
    review_result_id: str | None = None
    recovery_followup: bool = False


def _reader_scope(facts):
    """Choose reader publication only. The operation status and any unmet delivery remain unchanged."""
    if not isinstance(facts, dict) or facts.get("status") != "completed" or facts.get("error"):
        return None
    delivery = facts.get("delivery")
    results = facts.get("results")
    partial = isinstance(delivery, dict) and delivery.get("status") == "partial"
    if delivery is not None and not partial and (
            not isinstance(delivery, dict) or delivery.get("status") != "requirements_met" or delivery.get("missing")):
        return None
    if results:
        from .validation_followups import dataset_source
        from .request_details import registered_workflow_models
        from .workflow_contracts import STEP_PRODUCES_DATASET

        if not isinstance(results, list):
            return None
        scope = None
        for step in results:
            if not isinstance(step, dict) or step.get("status") != "completed" or step.get("error"):
                return None
            if isinstance(step.get("artifacts"), list) and step["artifacts"]:
                scope = scope or "inline"
                for artifact in step["artifacts"]:
                    if (not isinstance(artifact, dict) or artifact.get("available") is False or not artifact.get("result")
                            or not isinstance(artifact.get("evidence_ref"), dict) or not artifact.get("artifact_id")
                            or artifact["evidence_ref"].get("artifact_id") != artifact["artifact_id"]):
                        scope = "readers"
                continue
            if step.get("artifacts") == [] and "model_estimates" in step:
                if not registered_workflow_models(step):
                    return None
                scope = scope or "inline"
                continue
            entries = step.get("artifacts_without_result_view")
            if (step.get("artifacts") != [] or not isinstance(entries, list) or not entries
                    or not isinstance(step.get("operation_id"), str) or step["operation_id"] not in STEP_PRODUCES_DATASET):
                return None
            handoff = step.get("input_for_next_step")
            if (len(results) == 1 and isinstance(handoff, dict) and isinstance(step.get("step_id"), str)
                    and step["step_id"] and handoff.get("spec.source") == dataset_source(step["step_id"])):
                return "inline"
        return None if partial else scope
    if partial:
        return None
    estimates = facts.get("model_estimates")
    models = estimates.get("models") if isinstance(estimates, dict) else None
    if isinstance(models, list) and models and all(isinstance(model, dict) and model.get("evidence_ref") for model in models):
        return "readers"
    return None


CONTEXT_PAYLOAD_TYPES = frozenset({"message", "custom_message", "compaction"})


def _recovery_followup(projected, session_id):
    """Resume discovery after a stopped local step without reviving its forms or approvals."""
    tail = (e for e in reversed(projected) if e.entry_type in CONTEXT_PAYLOAD_TYPES)
    recent = list(islice(tail, 4))
    if len(recent) != 4 or any(e.session_id != session_id or e.entry_type != "message" for e in recent):
        return False
    question, stop, reply, call = (e.payload for e in recent)
    command = stop.get("command_id")
    if (not command or stop.get("error") != "analysis_recovery_limit" or stop.get("stop_reason") != "error"
            or question.get("role") != "user" or not isinstance(question.get("content"), str) or not question["content"]
            or reply.get("role") != "tool" or not call.get("discovery")
            or call.get("command_id") != command or reply.get("command_id") != command):
        return False
    from ..canonical import sha256_canonical
    from .recovery import same_analysis_request

    prior = next((e.payload.get("content") for e in tail if e.session_id == session_id
                  and e.entry_type == "message" and e.payload.get("role") == "user"), None)
    return bool(prior and same_analysis_request(question["content"], (sha256_canonical(prior),)))


def _review_result_id(projected, ids, result, command_id, messages):
    """Keep one bounded local receipt through its own server-requested revision."""
    if len(ids) < 4 or ids[-4] != result.entry_id:
        return None
    from .core_parts.finish import ANSWER_CHECKS
    from ..services.operation_presentation import RESULT_VIEW_CHARS
    from .protocol import CONTINUATION_NOTE

    tail = list(islice((e for e in reversed(projected) if e.entry_type in CONTEXT_PAYLOAD_TYPES), 4))
    content = messages[-4].get("content") or ""
    if ([e.entry_id for e in reversed(tail)] != ids[-4:] or any(e.session_id != result.session_id for e in tail)
            or (result.payload["metadata"].get("delivery") or {}).get("status") == "partial"
            or len(content) > RESULT_VIEW_CHARS):
        return None
    feedback, draft, continuation, _ = tail
    note, answer, check = continuation.payload, draft.payload, feedback.payload
    name = check.get("name")
    if (continuation.entry_type == "custom_message" and note.get("message_type") == "agent_continuation"
            and note.get("model_role") == "user" and note.get("name") == "workbench_continuation"
            and note.get("content") == CONTINUATION_NOTE
            and draft.entry_type == "message" and answer.get("role") == "assistant" and not answer.get("tool_calls")
            and answer.get("stop_reason") == "revised" and answer.get("command_id") == command_id
            and feedback.entry_type == "custom_message" and check.get("model_role") == "user"
            and name in ANSWER_CHECKS and name == check.get("message_type") and isinstance(answer.get(name), dict)
            and check.get("metadata") == {**answer[name], "command_id": command_id}):
        return result.entry_id
    return None


def latest_focus(repository, session_id):
    from .session import EntryRef

    for entry in reversed(repository.get_branch(session_id, payload_entry_types=frozenset())):
        if entry.entry_type == "custom_message":
            payload = repository.get_entry(EntryRef(entry.session_id, entry.entry_id)).payload
            if payload.get("name") == "workbench_agent_focus":
                return payload["metadata"]["focus"]
    return None


def latest_workbench_context(branch):
    for entry in reversed(branch):
        if entry.entry_type == "custom_message" and entry.payload.get("name") == "workbench_context":
            return entry.payload if entry.payload.get("audience", "model") == "model" else {}
    return {}


def _ordered_context(branch, chronological_state=False):
    project = any(entry.entry_type in CONTEXT_PAYLOAD_TYPES and
                  entry.payload.get("name") == "workbench_global_agent_protocol" for entry in branch)
    return _project(branch, chronological_state=chronological_state or project), project


def _summary_message(payload):
    summary = payload.get("summary")
    if isinstance(summary, str):
        verified = payload.get("verified", True) is not False
        return {
            "role": "system",
            "content": (
                "Summary of the earlier part of this conversation (the messages it replaces "
                "are still on record; inspect results again by id when you need detail):\n"
                + summary
                if verified
                else "Summary of the earlier part of this conversation. Some numbers in it could "
                "not be matched to the conversation, so do not cite numbers from it: inspect "
                "them again by id.\n" + summary
            ),
            "name": SUMMARY_NAME if verified else UNVERIFIED_SUMMARY_NAME,
            SUMMARY_SCOPE: payload.get(SUMMARY_SCOPE),
        }


def _context_entries(projected, session_id, project, include_failed=False):
    """Index tool receipts before rendering the proposal records that precede them."""
    shown_proposals: dict[str, dict[str, Any]] = {}
    user_command = None
    for entry in projected:
        if entry.entry_type == "message" and entry.payload.get("role") == "user":
            user_command = entry.payload.get("command_id")
        content = entry.payload.get("content")
        if (entry.entry_type == "message" and entry.payload.get("role") == "tool"
                and isinstance(content, str) and '"proposal_id"' in content):
            _note_tool_proposal(content, shown_proposals)
    for entry in projected:
        if entry.entry_type not in CONTEXT_PAYLOAD_TYPES:
            continue
        payload = dict(entry.payload)
        if entry.entry_type == "message":
            if not isinstance(payload.get("role"), str) or not isinstance(payload.get("content"), str):
                continue
            message = conversation_message(payload, include_failed=include_failed)
            if message is not None:
                yield entry, message
                if (note := delivery_gap(message, payload)) is not None:
                    yield entry, note
        elif entry.entry_type == "compaction":
            if (message := _summary_message(payload)) is not None:
                yield entry, message
        elif payload.get("audience", "model") == "model":
            if payload.get("name") in PREFETCH_NAMES:
                command = (payload.get("metadata") or {}).get("request_command")
                if entry.session_id != session_id or (command and command != user_command):
                    continue
            content = model_custom_content(payload, project_result=project and entry.session_id == session_id)
            if not isinstance(content, str):
                continue
            role = ("user" if payload.get("model_role") == "user"
                    and payload.get("name") != "workbench_operation_result" else "system")
            content = _proposal_record_content(payload, content, shown_proposals)
            if isinstance(payload.get("attachment"), dict) and payload["attachment"].get("kind") == "image":
                yield entry, {"role": role, "content": content, "name": payload.get("name"),
                              "attachment_image": payload["attachment"]}
            else:
                yield entry, {"role": role, "content": content, "name": payload.get("name", "workbench")}


def messages_for_usage(branch, session_id):
    """Use the request renderer on the transcript branch without computing an unused request digest."""
    projected, project = _ordered_context(branch)
    return (message for _, message in _context_entries(projected, session_id, project))


class ContextBuilder:
    """Build model messages from a resolved branch without hidden truncation."""

    def __init__(self, repository: JsonlSessionRepository) -> None:
        self.repository = repository

    def build(
        self,
        session_id: str,
        *,
        leaf_entry_id: str | None = None,
        workbench_context: dict[str, Any] | None = None,
        include_failed_assistant_messages: bool = False,
        chronological_state: bool = False,
        review_command_id: str | None = None,
    ) -> ContextSnapshot:
        confirmed_fits = {}
        local_operation_results = set()
        last_result = None
        messages: list[dict[str, Any]] = []
        source_entry_ids: list[str] = []
        branch = self.repository.get_branch(session_id, leaf_entry_id=leaf_entry_id,
                                            payload_entry_types=CONTEXT_PAYLOAD_TYPES)
        projected, project = _ordered_context(branch, chronological_state)
        for entry, message in _context_entries(projected, session_id, project, include_failed_assistant_messages):
            messages.append(message)
            source_entry_ids.append(entry.entry_id)
            if entry.entry_type != "custom_message":
                continue
            payload = entry.payload
            if (entry.session_id == session_id and payload.get("message_type") == "agent_operation_result"
                    and payload.get("name") == "workbench_operation_result"):
                local_operation_results.add(entry.entry_id)
                last_result = entry
                from .request_details import confirmed_fit_preview
                preview = confirmed_fit_preview(payload.get("metadata"))
                if preview:
                    confirmed_fits[entry.entry_id] = preview

        if workbench_context:
            messages.append(
                {
                    "role": "system",
                    "content": json.dumps(workbench_context, ensure_ascii=False, sort_keys=True),
                    "name": "workbench_context",
                }
            )
        serialized = json.dumps(messages, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        fingerprint = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        scope = _reader_scope(last_result.payload.get("metadata")) if last_result is not None else None
        review = (_review_result_id(projected, source_entry_ids, last_result, review_command_id, messages)
                  if review_command_id and scope and not workbench_context else None)
        completed = (scope is not None and len(source_entry_ids) >= 2
                     and source_entry_ids[-2] == last_result.entry_id
                     and messages[-1].get("name") == "workbench_continuation")
        return ContextSnapshot(messages=messages, fingerprint=fingerprint, source_entry_ids=source_entry_ids,
                               local_operation_results=frozenset(local_operation_results), confirmed_fits=confirmed_fits,
                               continuing_completed_result=completed or review is not None,
                               inline_results=scope == "inline", review_result_id=review,
                               recovery_followup=bool(messages and messages[-1].get("role") == "user"
                                                      and _recovery_followup(projected, session_id)))


def project_published_contracts(snapshot: ContextSnapshot, tools: list[dict[str, Any]]) -> ContextSnapshot:
    """Elide schema fields only when their exact declaration is in this request.

    This is a model view, not an execution reference or a mutation of the WAL.
    Scientific evidence, errors, approval records and other tool results stay full.
    """
    from .protocol import _reference_step_spec, step_reference

    calls = set()
    for message in snapshot.messages:
        if message.get("role") != "assistant":
            continue
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            if call.get("tool_id", function.get("name")) == "inspect_operation_contract":
                calls.add(call.get("tool_call_id", call.get("id")))
    candidates = [message for message in snapshot.messages
                  if message.get("role") == "tool" and message.get("name") == "inspect_operation_contract"
                  and message.get("tool_call_id") in calls]
    protocols = [message.get("content") for message in snapshot.messages
                 if message.get("role") == "system" and message.get("name") == "workbench_agent_protocol"]
    declarations = [tool.get("input_schema") for tool in tools if tool.get("tool_id") == "run_operation"]
    if not candidates or len(protocols) != 1 or len(declarations) != 1:
        return snapshot
    schema = declarations[0]
    if not isinstance(protocols[0], str) or not isinstance(schema, dict):
        return snapshot
    references = step_reference()
    lines = set(protocols[0].splitlines())
    published = {name: spec for name, spec in references.items()
                 if "      " + name + ": " + json.dumps(spec, ensure_ascii=False, separators=(",", ":")) in lines}
    if not published:
        return snapshot

    def digest(value):
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                         separators=(",", ":"), allow_nan=False).encode()).hexdigest()

    def project(message):
        try:
            result = json.loads(message["content"])
        except (TypeError, ValueError):
            return message
        if not isinstance(result, dict) or result.get("ok") is not True or result.get("error") is not None:
            return message
        output = result.get("output")
        if not isinstance(output, dict) or output.get("status") == "partial" or output.get("omitted_sections") or output.get("truncated_sections"):
            return message
        contract = output.get("contract")
        if not isinstance(contract, dict) or contract.get("contract_owner") != "operation_registry":
            return message
        operation_id = contract.get("op_type")
        branches = [branch for branch in schema.get("oneOf", [])
                    if branch.get("properties", {}).get("operation_id", {}).get("const") == operation_id]
        if len(branches) != 1:
            return message
        properties = branches[0]["properties"]
        version = properties.get("operation_version", {}).get("const")
        editable = properties.get("changes")
        if version is None or contract.get("schema_id") != f"{operation_id}@{version}" or contract.get("editable_schema") != editable:
            return message
        vocabulary = contract.get("step_vocabulary")
        if not isinstance(vocabulary, dict) or vocabulary.get("unknown_step_operation_ids"):
            return message
        specs = vocabulary.get("step_operations")
        if not isinstance(specs, dict):
            return message
        for name, spec in specs.items():
            if name in references and (name not in published or not isinstance(spec, dict)
                                      or _reference_step_spec(spec) != published[name]):
                return message
        contract["editable_schema"] = {
            "published_in": f"run_operation.{operation_id}.changes",
            "schema_sha256": digest(editable),
        }
        for name, spec in specs.items():
            if name not in published:
                continue
            equal = [key for key, value in spec.items() if key in published[name] and published[name][key] == value]
            retained = {key: value for key, value in spec.items() if key not in equal}
            retained["same_as_published"] = {"name": "workbench_agent_protocol:" + name,
                                            "schema_sha256": digest(published[name]), "unchanged_fields": equal}
            specs[name] = retained
        content = json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False)
        return {**message, "content": content} if len(content.encode()) < len(message["content"].encode()) else message

    candidate_ids = {id(message) for message in candidates}
    messages = [project(message) if id(message) in candidate_ids else message for message in snapshot.messages]
    if messages == snapshot.messages:
        return snapshot
    serialized = json.dumps(messages, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return replace(snapshot, messages=messages, fingerprint=hashlib.sha256(serialized.encode()).hexdigest(),
                   source_entry_ids=list(snapshot.source_entry_ids))


# Proposal audit messages repeat the proposal the model already received in its
# run_operation tool result (the changes up to four times per confirmation). The
# projection keeps every field whose value is new for that proposal and names
# the rest; the stored audit record stays complete.
_PROPOSAL_RECORD_FIELDS = {"operation_proposal": "proposal", "operation_proposal_revision": "proposal",
                           "operation_confirmation": "confirmation"}
_PROPOSAL_IDENTITY = ("record_type", "proposal_id", "revision", "fingerprint", "status")


def _note_tool_proposal(content: str, shown: dict[str, dict[str, Any]]) -> None:
    try:
        output = json.loads(content).get("output")
    except (ValueError, AttributeError):
        return
    proposal = output.get("proposal") if isinstance(output, dict) else None
    if isinstance(proposal, dict) and isinstance(proposal.get("proposal_id"), str):
        shown[proposal["proposal_id"]] = {**shown.get(proposal["proposal_id"], {}), **proposal}


def _proposal_record_content(payload: dict[str, Any], content: str, shown: dict[str, dict[str, Any]]) -> str:
    record = payload.get(_PROPOSAL_RECORD_FIELDS.get(payload.get("message_type"), ""))
    if not isinstance(record, dict) or not isinstance(record.get("proposal_id"), str):
        return content
    if content != json.dumps(record, ensure_ascii=False, sort_keys=True):
        return content  # already bounded to a summary
    prior = shown.get(record["proposal_id"])
    shown[record["proposal_id"]] = {**(prior or {}), **record}
    if prior is None or prior.get("fingerprint") != record.get("fingerprint"):
        return content
    compact = {key: value for key, value in record.items() if key in _PROPOSAL_IDENTITY or prior.get(key) != value}
    if len(compact) == len(record):
        return content
    compact["repeated_fields"] = sorted(set(record) - set(compact))
    compact["repeated_fields_note"] = "Same values as already shown above for this proposal and fingerprint."
    return json.dumps(compact, ensure_ascii=False, sort_keys=True)


_STANDING_ORDER = {name: index for index,name in enumerate([
    "workbench_global_agent_protocol", "workbench_agent_protocol", "workbench_agent_identity",
    "workbench_instructions", "workbench_context", "workbench_agent_focus", "workbench_project_recall",
])}


def _project(branch: list[SessionTreeEntry], *, chronological_state: bool = False) -> list[SessionTreeEntry]:
    """Latest standing layers lead a stable prefix; dialogue keeps its order."""
    latest = {str(entry.payload.get("name")):entry for entry in branch if is_standing(entry)}
    head = sorted(latest.values(),key=lambda entry:_STANDING_ORDER[str(entry.payload["name"])])
    found = latest_compaction(branch)
    start = live_start(branch) if found is not None else 0
    tail = [entry for entry in branch[start:] if entry.entry_type != "compaction" and not is_standing(entry)]
    if chronological_state:
        volatile = {"workbench_context", "workbench_agent_focus", "workbench_project_recall"}
        head = [entry for entry in head if entry.payload["name"] not in volatile]
        carried = {entry.payload["name"]: entry for entry in islice(branch, start)
                   if is_standing(entry) and entry.payload.get("name") in volatile}
        head.extend(carried.values())
        tail = [entry for entry in branch[start:] if entry.entry_type != "compaction"
                and (not is_standing(entry) or entry.payload.get("name") in volatile)]
    return [*head,*([found[1]] if found is not None else []),*tail]
