"""Typed navigation views and the records used for one project read."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Required, get_args

from typing_extensions import TypedDict

from .events import AgentEvent
from .operations import OperationRecord


NavigationKind = Literal[
    "graph_node", "agent_session", "agent_entry", "chain", "fork", "run", "operation", "diff", "proposal"
]
NavigationRelation = Literal["source", "parent", "child", "result", "audit", "context"]
NavigationView = Literal["graph", "agent"]


class NavigationHref(TypedDict, total=False):
    """Where a reference opens: a view plus the identifiers it selects by."""

    view: Required[NavigationView]
    run_id: str
    node_ref: str
    node_hash: str
    forest_node_key: str
    session_id: str
    chain_id: str
    entry_id: str
    fork_id: str
    operation_record_id: str
    diff: str
    proposal_id: str


@dataclass(frozen=True)
class AgentNavigationRef:
    kind: NavigationKind
    id: str
    label: str
    relation: NavigationRelation
    available: bool
    href: NavigationHref
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in get_args(NavigationKind):
            raise ValueError(f"unknown navigation kind: {self.kind!r}")
        if self.relation not in get_args(NavigationRelation):
            raise ValueError(f"unknown navigation relation: {self.relation!r}")
        if self.href.get("view") not in get_args(NavigationView):
            raise ValueError(f"unknown navigation view: {self.href.get('view')!r}")
        unknown = set(self.href) - set(NavigationHref.__annotations__)
        if unknown:
            raise ValueError(f"unknown navigation href keys: {sorted(unknown)}")

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "kind": self.kind,
            "id": self.id,
            "label": self.label,
            "relation": self.relation,
            "available": self.available,
            "href": dict(self.href),
        }
        if self.reason is not None:
            result["reason"] = self.reason
        return result


@dataclass(frozen=True)
class AgentHierarchyNode:
    ref: AgentNavigationRef
    status: str | None
    children: tuple["AgentHierarchyNode", ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref.to_dict(),
            "status": self.status,
            "children": [child.to_dict() for child in self.children],
        }


@dataclass(frozen=True)
class AgentActivityItem:
    """Read-only AI Activity projection of one durable operation record."""

    activity_id: str
    at: str
    main: AgentNavigationRef
    chain: AgentNavigationRef
    operation: AgentNavigationRef
    diff: AgentNavigationRef | None
    status: str
    links: tuple[AgentNavigationRef, ...]
    diff_ref: dict[str, Any] | None
    verification: dict[str, Any]
    effect_status: str
    projection_status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "operation",
            "activity_id": self.activity_id,
            "at": self.at,
            "main": self.main.to_dict(),
            "chain": self.chain.to_dict(),
            "operation": self.operation.to_dict(),
            "diff": self.diff.to_dict() if self.diff is not None else None,
            "status": self.status,
            "links": [link.to_dict() for link in self.links],
            "diff_ref": dict(self.diff_ref) if self.diff_ref is not None else None,
            "verification": dict(self.verification),
            "effect_status": self.effect_status,
            "projection_status": self.projection_status,
        }


@dataclass(frozen=True)
class AgentActivityEventItem:
    """Read-only AI Activity projection of one durable Agent event.

    Event payloads are deliberately reduced to a bounded, structured detail
    object. Navigation links are resolved from durable operation/proposal
    records and verified graph/session stores rather than from model prose.
    """

    activity_id: str
    at: str
    seq: int
    event_type: str
    session: AgentNavigationRef
    main: AgentNavigationRef
    chain: AgentNavigationRef
    command_id: str | None
    details: dict[str, Any]
    links: tuple[AgentNavigationRef, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "event",
            "activity_id": self.activity_id,
            "at": self.at,
            "seq": self.seq,
            "event_type": self.event_type,
            "session": self.session.to_dict(),
            "main": self.main.to_dict(),
            "chain": self.chain.to_dict(),
            "command_id": self.command_id,
            "details": dict(self.details),
            "links": [link.to_dict() for link in self.links],
        }


@dataclass(frozen=True)
class AgentNavigationProjection:
    subject: AgentNavigationRef
    links: tuple[AgentNavigationRef, ...]
    last_event_seq: int
    hierarchy: AgentHierarchyNode | None = None

    def to_dict(self) -> dict[str, Any]:
        result = {
            "subject": self.subject.to_dict(),
            "links": [link.to_dict() for link in self.links],
            "last_event_seq": self.last_event_seq,
        }
        if self.hierarchy is not None:
            result["hierarchy"] = self.hierarchy.to_dict()
        return result


def main_session_id(metadata):
    return next((row["session_id"] for row in metadata if row.get("role") == "main"), "agent_main")


class ActivitySnapshot:
    """Resolve a page and its hierarchy from the same records, scoped to one request."""

    def __init__(self, metadata, chains, operations):
        self.sessions = {str(row["session_id"]): row for row in metadata if row.get("session_id")}
        self.main_id = main_session_id(metadata)
        self.chains = {str(row["chain_id"]): row for row in chains if row.get("chain_id")}
        self.records = {record.record_id: record for record in operations}
        self.by_chain: dict[str, list[OperationRecord]] = {}
        for record in sorted(operations, key=lambda item: item.record_id):
            self.by_chain.setdefault(record.chain_id, []).append(record)
        self.proposals = {}
        self.links: dict[str, tuple[AgentNavigationRef, ...]] = {}


def event_identity(event: AgentEvent):
    payload = event.payload
    proposal = payload.get("proposal")
    references = (
        (payload.get("record_id"), payload.get("operation_record_id")),
        (payload.get("proposal_id"), proposal.get("proposal_id") if isinstance(proposal, dict) else None),
    )
    result = []
    for pair in references:
        ids = [value for value in pair if value is not None]
        if any(not isinstance(value, str) or not value or value != ids[0] for value in ids):
            return None
        result.append(ids[0] if ids else None)
    return tuple(result)


def event_details(event: AgentEvent) -> dict[str, Any]:
    """Keep event rows useful without projecting unbounded transcript data."""

    payload = event.payload
    details: dict[str, Any] = {}
    scalar_keys = (
        "record_id",
        "operation_record_id",
        "proposal_id",
        "operation_id",
        "operation_version",
        "status",
        "tool_id",
        "tool_call_id",
        "target_run_id",
        "source_run_id",
        "source_node_ref",
        "child_chain_id",
        "child_session_id",
        "fork_id",
        "revision",
        "active_head_run_id",
        "run_family_id",
        "stop_reason",
    )
    for key in scalar_keys:
        if key in payload and isinstance(payload[key], (str, int, float, bool)):
            details[key] = payload[key]
    for parent_key, child_keys in (
        ("target", ("run_id", "node_ref", "node_hash", "forest_node_key")),
        ("preconditions", ("context_version", "active_head_run_id", "owner_resolution")),
        ("execution", scalar_keys),
        ("outputs", ("status", "target_run_id", "fork_id", "child_chain_id", "child_session_id")),
    ):
        nested = payload.get(parent_key)
        if not isinstance(nested, dict):
            continue
        for key in child_keys:
            if key in nested and isinstance(nested[key], (str, int, float, bool)):
                details.setdefault(key, nested[key])
    error = payload.get("error")
    if isinstance(error, dict):
        bounded_error = {
            key: value
            for key, value in error.items()
            if key in {"type", "phase", "code", "message"}
            and isinstance(value, (str, int, float, bool))
        }
        if bounded_error:
            details["error"] = bounded_error
    return details
