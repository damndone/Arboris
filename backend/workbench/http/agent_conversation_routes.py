"""List, rename, archive and delete the project's Agent conversations."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from ..agent.conversation_organizer import organized_conversations, place_conversation
from ..agent.conversations import summary
from ..agent.session import SessionHasBranchesError
from ..api_errors import WorkbenchAPIError
from ..jsonl_store import JournalChangedError
from .agent_route_runtime import _ACTIVE_TURNS, _RESERVED_TURNS, _TURN_RESERVATION_LOCK
from ..agent.turn_runtime import active_turn_key as _active_turn_key
from .agent_route_context import _get_session, _project_root
from .responses.agent import AgentConversation, AgentConversationDeleted, AgentConversationLocation, AgentConversations
from .typed_routes import TypedAPIRoute

router = APIRouter(route_class=TypedAPIRoute)


def _conversation_session(root, session_id):
    try:
        return _get_session(root, session_id)
    except (JournalChangedError, OSError) as exc:
        raise WorkbenchAPIError(status_code=409, code="AGENT_CONVERSATION_CHANGED",
                                message="Reopen the project and check the conversation files.",
                                details={"session_id": session_id}) from exc


@router.get("/agent/conversations")
def list_agent_conversations(project_root: str, include_archived: bool = False) -> AgentConversations:
    """Conversations someone wrote in, most recently active first."""
    root = _project_root(project_root)
    return {"conversations": organized_conversations(root, include_archived=include_archived)}


class AgentConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: A new title; an empty one returns to the first-message title.
    title: str | None = Field(default=None, max_length=120)
    archived: bool | None = None
    trashed: bool | None = Field(default=None, strict=True)
    desktop_notifications: bool | None = Field(default=None, strict=True)


@router.patch("/agent/conversations/{session_id}")
def update_agent_conversation(session_id: str, project_root: str, body: AgentConversationUpdate) -> AgentConversation:
    """Rename, archive or restore a conversation; its messages are unchanged."""
    root = _project_root(project_root)
    repository, _events, _metadata = _conversation_session(root, session_id)
    fields: dict[str, object] = {}
    if "title" in body.model_fields_set:
        fields["title"] = (body.title or "").strip() or None
    if body.archived is not None:
        fields["archived"] = True if body.archived else None
    if body.desktop_notifications is not None:
        from ..agent.desktop_notifications import supported
        if body.desktop_notifications and not supported():
            raise WorkbenchAPIError(status_code=422, code="DESKTOP_NOTIFICATIONS_UNAVAILABLE",
                message="Desktop notifications require the backend to run on this Mac.", details={})
        fields["desktop_notifications"] = body.desktop_notifications
    if body.trashed is not None:
        fields["trashed"] = True if body.trashed else None
    with _TURN_RESERVATION_LOCK:
        if body.trashed:
            _require_inactive(root, session_id, repository.get_metadata(session_id))
        metadata = repository.update_metadata(session_id, **fields)
    item = summary(repository, metadata)
    if item is None:
        raise WorkbenchAPIError(status_code=409, code="AGENT_CONVERSATION_EMPTY",
                                message="This conversation has no messages yet.", details={"session_id": session_id})
    return item


def _require_inactive(root, session_id, metadata):
    key = _active_turn_key(root, session_id)
    if key in _ACTIVE_TURNS or key in _RESERVED_TURNS or metadata.get("status") in {"running", "queued", "cancelling"}:
        raise WorkbenchAPIError(status_code=409, code="AGENT_TURN_IN_PROGRESS",
                                message="Stop the current turn first.", details={"session_id": session_id})


class AgentConversationMove(BaseModel):
    model_config = ConfigDict(extra="forbid")
    destination_root: str = Field(min_length=1)


@router.post("/agent/conversations/{session_id}/move")
def move_agent_conversation(session_id: str, project_root: str, body: AgentConversationMove) -> AgentConversationLocation:
    """Change the local list placement only. Keep all authorizations, data and logs in the source project."""
    root = _project_root(project_root)
    destination = _project_root(body.destination_root)
    repository, _, _metadata = _conversation_session(root, session_id)
    with _TURN_RESERVATION_LOCK:
        metadata = repository.get_metadata(session_id)
        _require_inactive(root, session_id, metadata)
        if metadata.get("trashed") or not summary(repository, metadata):
            raise WorkbenchAPIError(status_code=409, code="AGENT_CONVERSATION_UNAVAILABLE",
                                    message="Select an existing conversation first.", details={})
        try:
            place_conversation(root, session_id, destination)
        except (ValueError, OSError) as exc:
            raise WorkbenchAPIError(status_code=409, code="AGENT_CONVERSATION_CHANGED",
                                    message="Check the local project locations and try again.", details={}) from exc
    return {"session_id": session_id}


@router.delete("/agent/conversations/{session_id}")
def delete_agent_conversation(session_id: str, project_root: str) -> AgentConversationDeleted:
    """Delete a conversation's messages and live event log.

    The analysis ledger, proposals and operation records stay: they record
    what changed in the data and models, whoever asked for it.
    """
    root = _project_root(project_root)
    repository, events, _metadata = _conversation_session(root, session_id)
    with _TURN_RESERVATION_LOCK:
        key = _active_turn_key(root, session_id)
        if key in _ACTIVE_TURNS or key in _RESERVED_TURNS:
            raise WorkbenchAPIError(status_code=409, code="AGENT_TURN_IN_PROGRESS",
                                    message="The Agent is still answering in this conversation; stop it first.",
                                    details={"session_id": session_id})
        try:
            with events.confirmed_removal(session_id):
                repository.delete_session(session_id)
        except (JournalChangedError, OSError) as exc:
            raise WorkbenchAPIError(
                status_code=409, code="AGENT_CONVERSATION_CHANGED",
                message="Check the conversation files and reopen the project before retrying.",
                details={"session_id": session_id},
            ) from exc
        except SessionHasBranchesError as exc:
            raise WorkbenchAPIError(
                status_code=409, code="AGENT_CONVERSATION_HAS_BRANCHES",
                message="Other conversations continue from this one. Archive it, or delete those first.",
                details={"session_id": session_id, "branches": exc.branches},
            ) from exc
        except ValueError as exc:
            raise WorkbenchAPIError(status_code=409, code="AGENT_TURN_IN_PROGRESS", message=str(exc),
                                    details={"session_id": session_id}) from exc
    return {"session_id": session_id, "deleted": True}
