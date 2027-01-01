"""agent route projection: extracted HTTP responsibility."""
from __future__ import annotations
from datetime import datetime
from pathlib import Path
from typing import Any
from ..agent.compaction import CompactionPolicy, estimate_message_tokens, estimate_text_tokens
from ..agent.context import CONTEXT_PAYLOAD_TYPES, latest_workbench_context, messages_for_usage
from ..agent.navigation import AgentNavigationProjector
from ..agent.operations import OperationRegistry, UnknownOperationError
from ..agent.proposals import ProposalStore
from ..agent.session import JsonlSessionRepository
from ..agent.proposal_text import proposal_lines
from ..agent.tool_activity import describe_tool_call
from ..api_errors import ERROR_RUN_NOT_FOUND, WorkbenchAPIError
from ..services.dataset_view import run_labels
from .agent_route_permissions import _session_grant_class

def _seconds_between(start: Any, end: str) -> float | None:
    try:
        return round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds(), 1)
    except (TypeError, ValueError):
        return None


#: The only entry types whose payloads the transcript reads; checkpoints and receipts
#: (most of a long log) are not parsed for it.
_TRANSCRIPT_PAYLOAD_TYPES = CONTEXT_PAYLOAD_TYPES | {"tool_intent", "chart_appearance"}


_SENT_BACK_BY = {"plan_save": "plan_check", "numeric_hold": "number_check"}


def _messages(repository: JsonlSessionRepository, session_id: str, *, branch=None) -> list[dict[str, Any]]:
    from ..agent.completion_saved_report import published_report
    result: list[dict[str, Any]] = []
    attachments: list[dict[str, Any]] = []  # shown on the message they came with
    projector = AgentNavigationProjector(repository.root.parent)
    if branch is None:
        branch = repository.get_branch(session_id, payload_entry_types=_TRANSCRIPT_PAYLOAD_TYPES)
    try:
        links = projector.entry_links(session_id, [entry for entry in branch if entry.entry_type == "message"])
    except (KeyError, ValueError):
        links = {}
    shown_charts = {}
    appearances = {}
    calls: dict[str, Any] = {}  # tool_call_id -> the call, for describing its result
    started: dict[str, Any] = {}  # tool_call_id -> when the tool began
    last_candidate = None
    for entry in branch:
        if entry.entry_type == "chart_appearance":
            appearances[(entry.session_id, entry.payload.get("chart_id"))] = entry
            continue
        if entry.entry_type == "custom_message" and entry.payload.get("message_type") == "completion_recovery":
            if last_candidate and last_candidate[:3] == (
                entry.session_id, entry.payload.get("command_id"), entry.payload.get("candidate_entry_id")
            ):
                last_candidate[3].update(stop_reason="revised", withdrawn_by=_SENT_BACK_BY.get(
                    entry.payload.get("recovery_scope"), "delivery_check"))
                last_candidate[3].pop("saved_report", None)
            continue
        if entry.entry_type == "tool_intent" and isinstance(entry.payload.get("tool_call"), dict):
            started[str(entry.payload["tool_call"].get("tool_call_id"))] = entry.created_at
            continue
        if entry.entry_type == "compaction" and isinstance(entry.payload.get("summary"), str):
            result.append({
                "entry_id": entry.entry_id,
                "at": entry.created_at,
                "role": "summary",
                "content": entry.payload["summary"],
                "name": "context_compaction",
                "stop_reason": None,
                "error": None,
                "navigation": [],
                "compaction": {
                    "trigger": str(entry.payload.get("trigger") or "auto"),
                    "tokens_before": int(entry.payload.get("tokens_before") or 0),
                    "verified": entry.payload.get("verified") is not False,
                    "unverified_numbers": [str(item) for item in entry.payload.get("unverified_numbers") or []],
                    "summarized_messages": len(entry.payload.get("summarized_entry_ids") or []),
                },
            })
            continue
        if entry.entry_type == "custom_message" and isinstance(entry.payload.get("attachment"), dict):
            attachments.append(entry.payload["attachment"])
            continue
        if entry.entry_type != "message":
            continue
        role = entry.payload.get("role")
        content = entry.payload.get("content")
        if not isinstance(role, str) or not isinstance(content, str):
            continue
        message = {
            "entry_id": entry.entry_id,
            "at": entry.created_at,
            "role": role,
            "content": content,
            # Tool entries carry the tool id in `name`; the panel projects
            # it as the typed status label instead of a generic "tool".
            "name": entry.payload.get("name"),
            "stop_reason": entry.payload.get("stop_reason"),
            "error": entry.payload.get("error"),
        }
        if report := published_report(entry.payload):
            message["saved_report"] = report
        for call in entry.payload.get("tool_calls") or ():
            if isinstance(call, dict):
                calls[str(call.get("tool_call_id"))] = call
        if role == "tool":
            if message["name"] == "show_chart":
                shown_charts[(entry.session_id, entry.entry_id)] = message
            call_id = str(entry.payload.get("tool_call_id"))
            message["activity"] = {
                "target": describe_tool_call(str(entry.payload.get("name")), (calls.get(call_id) or {}).get("arguments")),
                "seconds": _seconds_between(started.get(call_id), entry.created_at),
            }
        if role == "user" and attachments:
            message["attachments"] = attachments
            attachments = []
        if isinstance(entry.payload.get("reasoning_content"), str) and entry.payload["reasoning_content"].strip():
            # Folded beside its step at the person's request (2026-10-31); events never carry it.
            message["reasoning"] = entry.payload["reasoning_content"]
        for check in ("numeric_check", "method_check"):
            if isinstance(entry.payload.get(check), dict):
                message[check] = entry.payload[check]
        if entry.payload.get("stop_reason") == "revised":
            from ..agent.core_parts.finish import ANSWER_CHECKS
            recorded = {"review": entry.payload.get("review_revision"),
                        **{name: isinstance(entry.payload.get(name), dict) for name in ANSWER_CHECKS},
                        "number_check": "numeric_check" in message}
            if reason := next((name for name, found in recorded.items() if found), None):
                message["withdrawn_by"] = reason
        if role == "assistant":
            if undone := entry.payload.get("undone_operations"):
                message["undone_operations"] = [{key: item.get(key) for key in ("title", "state", "reason")} for item in undone]
            from ..agent.completion import claims_completion, verification_view
            if view := verification_view(entry.payload.get("completion_check"), claimed=claims_completion(content),
                                         evidence_changed=bool(entry.payload.get("evidence_changed"))):
                message["verification"] = view
        # A legacy/corrupt entry must not make the whole session unreadable.
        message["navigation"] = [link.to_dict() for link in links.get(entry.entry_id) or ()]
        if role == "assistant" and message["stop_reason"] == "stop":
            last_candidate = (entry.session_id, entry.payload.get("command_id"), entry.entry_id, message)
        result.append(message)
    if appearances:
        from ..agent.chart_appearance import project_appearance
        for key, revision in appearances.items():
            if key in shown_charts:
                project_appearance(shown_charts[key], revision)
    return result


def _context_breakdown(messages) -> list[dict[str, Any]]:
    """What the next request holds, by kind, for the context panel."""

    totals: dict[str, int] = {}

    def add(label: str, tokens: int) -> None:
        if tokens > 0:
            totals[label] = totals.get(label, 0) + tokens

    for message in messages:
        tokens = estimate_message_tokens(message)
        name = str(message.get("name") or "")
        thinking = message.get("reasoning_content")
        if isinstance(thinking, str):
            used = estimate_text_tokens(thinking)
            add("Thinking", used)
            tokens -= used
        if message.get("role") == "tool":
            add("Tool results", tokens)
        elif "protocol" in name:
            add("System prompt", tokens)
        elif "skill" in name:
            add("Skills", tokens)
        elif "memory" in name:
            add("Memory", tokens)
        elif name:
            add("Workbench context", tokens)
        else:
            add("Messages", tokens)
    return [{"label": label, "tokens": tokens} for label, tokens in sorted(totals.items(), key=lambda kv: -kv[1])]


def _context_usage(branch, session_id: str, config) -> dict[str, Any]:
    """The next request's size as the server builds it (tools not included)."""

    policy = CompactionPolicy.from_config(config.context_window_tokens, supports_1m=config.supports_1m,
                                         explicit_limit=getattr(config, "context_limit_tokens", None))
    breakdown = _context_breakdown(messages_for_usage(branch, session_id))
    return {
        "breakdown": breakdown,
        "estimated_tokens": sum(part["tokens"] for part in breakdown),
        "window_tokens": policy.window,
        "window_declared": policy.window_declared,
        "compact_at_tokens": policy.threshold,
    }


def _public_session(
    repository: JsonlSessionRepository,
    session_id: str,
    metadata: dict[str, Any],
    config,
) -> dict[str, Any]:
    branch = repository.get_branch(session_id, leaf_entry_id=metadata.get("leaf_entry_id"),
                                   payload_entry_types=_TRANSCRIPT_PAYLOAD_TYPES)
    context = latest_workbench_context(branch).get("metadata")
    fingerprint = context.get("context_fingerprint") if isinstance(context, dict) else None
    from ..agent.conversations import conversation_title
    proposal_store = ProposalStore(repository.root)
    return {
        "session_id": session_id,
        "conversation_title": conversation_title(metadata, branch),
        "execution_mode": metadata.get("execution_mode", "ask"),
        "role": metadata.get("role"),
        "chain_id": metadata.get("chain_id"),
        "status": metadata.get("status"),
        "context_fingerprint": fingerprint if isinstance(fingerprint, str) else None,
        "model": config.model or None,
        "provider_id": config.provider_id or None,
        "context_window_tokens": config.context_window_tokens,
        "context": _context_usage(branch, session_id, config),
        "messages": _messages(repository, session_id, branch=branch),
        "proposals": _public_proposals(proposal_store, session_id),
        "chapters": [
            {"entry_id": str(chapter["entry_id"]), "title": str(chapter["title"]), "at": str(chapter["at"])}
            for chapter in metadata.get("chapters") or []
        ],
    }


def _public_proposals(store: ProposalStore, session_id: str) -> list[dict[str, Any]]:
    proposals: list[dict[str, Any]] = []
    registry = None
    for revision in store.latest_revisions_for_session(session_id):
        status = store.latest_status(revision.proposal_id)
        if status == "plan_prepared":
            continue
        if status == "pending" and registry is None:
            registry = OperationRegistry()
        proposals.append(_proposal_view(store, revision, status, registry))
    return proposals


def _proposal_view(store, revision, status, registry=None):
    proposal = revision.to_dict()
    proposal["status"] = status
    proposal["readable"] = proposal_lines(proposal, _proposal_labels(store, proposal))
    confirmation = store.latest_confirmation(revision.proposal_id)
    if confirmation is not None:
        proposal["confirmation"] = confirmation.to_dict()
    decision = store.latest_decision(revision.proposal_id)
    if decision is not None:
        proposal["decision"] = decision.to_dict()
    if status == "pending":
        repository = JsonlSessionRepository(store.root, create=False)
        try:
            cls = _session_grant_class(repository, registry or OperationRegistry(), revision,
                                       repository.get_metadata(revision.session_id))
        except (UnknownOperationError, KeyError, ValueError, WorkbenchAPIError):
            cls = None
        if cls is not None:
            proposal["session_grant_class"] = cls
    return proposal


def _proposal_labels(store: ProposalStore, proposal: dict[str, Any]) -> dict[str, str]:
    run_id = (proposal.get("target") or {}).get("run_id")
    if not run_id:
        return {}
    try:
        # ProposalStore lives under <project>/workbench.
        labels = run_labels(Path(store.root).parent, str(run_id))
    except (OSError, ValueError):
        return {}
    except WorkbenchAPIError as exc:
        if exc.code != ERROR_RUN_NOT_FOUND:
            raise
        return {}
    variable_labels = labels.get("variable_labels")
    return dict(variable_labels) if isinstance(variable_labels, dict) else {}

