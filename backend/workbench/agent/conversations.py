"""The project's Agent conversations as a list a person manages.

A conversation is a session log (agent/session.py). Titles and the archived
flag live in its metadata; deleting removes the log and its live event log
but never the analysis ledger, proposals or operation records, which are the
record of what changed in the data and models.
"""

from __future__ import annotations

import re
from typing import Any

from .session import JsonlSessionRepository

TITLE_CHARS = 60


_REQUEST = re.compile(
    r"^(?:can you |could you |please |would you |what |when |where |why |how |is |are |do |does |which "
    r"|analy[sz]e |check |compare |compute |calculate |estimate |explain |explore |find |fit |identify |model "
    r"|predict |report |show |summari[sz]e |test |verify |请|帮|比较|分析|计算|解释|验证|估计|检验|如何|是否)", re.I)
_COURTESY = re.compile(r"^(?:(?:(?:could|would|can) you |please |help me (?:to )?|请问|请你|请|帮我|麻烦你)\s*)+", re.I)
_OUTPUT_INSTRUCTION = re.compile(r"^(?:answer |reply |respond |round |write (?:only|your) |保留|回复|回答|只需)", re.I)


def _title_from(text: str) -> str:
    """Extract the request, skipping introductory context and output formatting. No extra LLM request."""
    lines = [" ".join(part.strip(" \t#>*-").split()) for part in re.split(r"[\r\n]+|(?<=[?!.])\s+|(?<=[。！？])", str(text)[:16384])]
    candidates = [line for line in lines if line]
    if not candidates:
        return "Conversation"
    choices = []
    for index, line in enumerate(candidates):
        request = _COURTESY.sub("", line).strip(" ,，")
        if not request or _OUTPUT_INSTRUCTION.match(request):
            continue
        score = 2 * bool(_REQUEST.match(line)) + 2 * line.endswith(("?", "？")) + (len(request) >= 8)
        choices.append((score, -index, request))
    title = max(choices)[2] if choices else candidates[0]
    title = title.strip(" .。*")
    if len(title) <= TITLE_CHARS:
        return title or "Conversation"
    compact = re.split(r"[,，;；]\s*", title, maxsplit=1)[0]
    if 12 <= len(compact) <= TITLE_CHARS:
        return compact
    start, end = title[:37], title[-21:]
    if " " in start:
        start = start.rsplit(" ", 1)[0]
    if " " in end:
        end = end.split(" ", 1)[1]
    return f"{start}…{end}"


def conversation_title(metadata, branch):
    title = metadata.get("title")
    if title:
        return str(title)
    user = next((e for e in branch if e.entry_type == "message" and e.payload.get("role") == "user"), None)
    return _title_from(str(user.payload.get("content") or "")) if user else ""


def _activity(repository, metadata, own):
    status = metadata.get("status")
    if status in {"running", "queued", "cancelling", "working"}:
        return "working"
    if status in {"failed", "error", "cancelled", "interrupted"}:
        return "failed"
    message = None
    for entry in reversed(own):
        if entry.entry_type == "turn_state" and entry.payload.get("stage") == "terminal":
            if entry.payload.get("final_status") in {"blocked", "failed", "cancelled", "interrupted"}:
                return "failed"
        if entry.entry_type == "message" and entry.payload.get("role") in {"user", "assistant"}:
            message = entry.payload
            break
        if entry.entry_type == "turn_input":
            return "idle"
    if not message or message.get("role") == "user":
        return "idle"
    reason = message.get("stop_reason")
    if reason in {"error", "cancelled", "interrupted", "timeout", "length"}:
        return "failed"
    if reason == "proposal_ready":
        from .proposals import ProposalStore
        store = ProposalStore(repository.root, create=False)
        if any(store.latest_status(item.proposal_id) == "pending"
               for item in store.latest_revisions_for_session(metadata["session_id"])):
            return "waiting"
        return "idle"
    if metadata.get("execution_mode") == "auto":
        from .plans import PlanStore
        plan = PlanStore(repository.root).current(metadata["session_id"])
        if plan and plan.status in {"draft", "needs_approval"} and plan.approved_version != plan.version:
            return "waiting"
    if (reason in {"needs_input", "approval_required", "clarification_required"}
            or str(message.get("content", "")).rstrip(" \n\t*").endswith(("?", "？"))):
        return "waiting"
    if reason in {"tool_calls", "revised"} or message.get("review_pending"):
        return "idle"
    return "completed"


def summary(repository: JsonlSessionRepository, metadata: dict[str, Any]) -> dict[str, Any] | None:
    """One conversation for the list; None for a session nobody wrote in."""

    session_id = str(metadata.get("session_id") or "")
    try:
        branch = repository.get_branch(session_id)
    except (KeyError, ValueError, OSError):
        return None
    own = [entry for entry in branch if entry.session_id == session_id]
    if not any(e.entry_type == "message" and e.payload.get("role") == "user" for e in branch):
        return None
    replies = [entry for entry in own if entry.entry_type == "message" and entry.payload.get("role") == "assistant"]
    focus = None
    for entry in branch:
        if entry.entry_type == "custom_message" and entry.payload.get("name") == "workbench_agent_focus":
            value = (entry.payload.get("metadata") or {}).get("focus")
            if isinstance(value, dict):
                focus = value
    role = metadata.get("role")
    # A whole-project conversation is "Project", not the focus's internal label
    # ("Global Agent · 2 runs · 1 families").
    about = (
        "Project" if (focus and focus.get("kind") == "project") or (role == "main" and not focus)
        else str(focus.get("label")) if focus and focus.get("label")
        else str(metadata.get("chain_id") or "").removeprefix("chain:") or "Analysis"
    )
    parent = metadata.get("inherited_parent_ref") or None
    from .desktop_notifications import supported
    notice = next((entry.payload for entry in reversed(own)
                   if entry.entry_type in {'desktop_notification_result', 'desktop_notification_attempt'}), None)
    return {
        "session_id": session_id,
        "role": role,
        "title": conversation_title(metadata, branch),
        "titled": bool(metadata.get("title")),
        "about": about,
        "focus": focus,
        "created_at": str(metadata.get("created_at") or branch[0].created_at),
        "last_active": branch[-1].created_at,
        "messages": sum(1 for entry in own if entry.entry_type == "message" and entry.payload.get("role") in {"user", "assistant"}),
        "replies": len(replies),
        "archived": bool(metadata.get("archived")),
        "trashed": bool(metadata.get("trashed")),
        "activity": _activity(repository, metadata, own),
        "status": metadata.get("status"),
        "forked_from": parent.get("session_id") if isinstance(parent, dict) else None,
        "desktop_notifications": metadata.get("desktop_notifications") is True,
        "desktop_notifications_supported": supported(),
        "desktop_notification_status": notice.get('status') if notice else None,
    }


def list_conversations(repository: JsonlSessionRepository, *, include_archived: bool = False) -> list[dict[str, Any]]:
    items = []
    for metadata in repository.list_metadata():
        if (metadata.get("archived") or metadata.get("trashed")) and not include_archived:
            continue
        item = summary(repository, metadata)
        if item is not None:
            items.append(item)
    items.sort(key=lambda item: item["last_active"], reverse=True)
    return items
