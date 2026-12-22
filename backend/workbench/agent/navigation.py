"""Read-only navigation projections across Agent and Workbench records."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from ..api_errors import WorkbenchAPIError
from ..repository.run_repository import require_run_root
from .chains import ChainStore, ForkStore
from .events import AgentEvent, AgentEventStream
from .operations import OperationRecord, OperationRecordStore
from .proposals import ProposalStore
from .session import EntryRef, JsonlSessionRepository
from .navigation_views import (
    ActivitySnapshot, AgentActivityEventItem, AgentActivityItem, AgentHierarchyNode, AgentNavigationProjection,
    AgentNavigationRef, NavigationHref, NavigationKind, NavigationRelation, NavigationView, event_details,
    event_identity, main_session_id,
)


class AgentNavigationProjector:
    """Resolve verified navigation links from the current project root.

    The constructor deliberately receives the project root, not the
    ``workbench/`` storage root: Agent records live below ``workbench/`` while
    run/node validation lives below ``runs/``.
    """

    def __init__(self, project_root: Path | str) -> None:
        self.project_root = Path(project_root).expanduser().resolve()
        self.workbench_root = self.project_root / "workbench"
        self.repository = JsonlSessionRepository(self.workbench_root, create=False)
        self.events = AgentEventStream(self.workbench_root, create=False)
        self.chains = ChainStore(self.workbench_root, create=False)
        self.forks = ForkStore(self.workbench_root, create=False)
        self.proposals = ProposalStore(self.workbench_root, create=False)
        self.operations = OperationRecordStore(self.workbench_root, create=False)

    def _snapshot(self) -> ActivitySnapshot:
        return ActivitySnapshot(self.repository.list_metadata(), self.chains.list_records(), self.operations.list_records())

    def session(self, session_id: str) -> AgentNavigationProjection:
        page = self._snapshot()
        metadata = page.sessions.get(session_id)
        if metadata is None:
            raise KeyError(f"unknown session: {session_id}")
        links = [self._session_ref(page.main_id, relation="parent")]
        chain_id = _optional_str(metadata.get("chain_id"))
        if chain_id:
            links.append(self._chain_ref(page.chains.get(chain_id), relation="parent", identifier=chain_id))
        unique = {(link.kind, link.id, link.relation): link for link in links}
        for record in page.records.values():
            if self._record_touches_session(record, session_id):
                for link in self._links(page, record):
                    unique.setdefault((link.kind, link.id, link.relation), link)
        return AgentNavigationProjection(
            subject=self._session_ref(session_id, relation="context"), links=tuple(unique.values()),
            last_event_seq=self._last_event_seq(session_id), hierarchy=self._build_hierarchy(page),
        )

    def operation(self, record_id: str) -> AgentNavigationProjection:
        record = self.operations.get(record_id)
        subject = self._operation_ref(record, relation="audit")
        links: list[AgentNavigationRef] = []
        self._append_unique(
            links,
            self._session_ref(record.agent_session_id, relation="context"),
        )
        main = main_session_id(self.repository.list_metadata())
        self._append_unique(links, self._session_ref(main, relation="parent"))
        self._append_record_links(links, record)
        return AgentNavigationProjection(
            subject=subject,
            links=tuple(links),
            last_event_seq=self._last_event_seq(record.agent_session_id),
        )

    def _links(self, page, record):
        if record.record_id not in page.links:
            links = []
            self._append_record_links(links, record, page)
            page.links[record.record_id] = tuple(links)
        return page.links[record.record_id]

    def activity_page(self):
        page = self._snapshot()
        hierarchy = self.activity_hierarchy(page)
        return {
            "activities": [row.to_dict() for row in self.activity(page)],
            "events": [row.to_dict() for row in self.activity_events(page)],
            "hierarchy": hierarchy.to_dict() if hierarchy else None,
        }

    def activity(self, page=None) -> tuple[AgentActivityItem, ...]:
        page = page or self._snapshot()
        main = self._session_ref(page.main_id, relation="parent")
        records = sorted(page.records.values(), key=lambda r: (r.updated_at or r.created_at, r.record_id), reverse=True)
        return tuple(AgentActivityItem(
            activity_id=record.record_id, at=record.updated_at or record.created_at, main=main,
            chain=self._chain_ref(page.chains.get(record.chain_id), relation="parent", identifier=record.chain_id),
            operation=self._operation_ref(record, relation="audit"), diff=self._diff_ref(record),
            status=record.status, links=tuple(link for link in self._links(page, record) if link.kind != "operation"),
            diff_ref=dict(record.diff_ref) if record.diff_ref is not None else None,
            verification=dict(record.verification), effect_status=record.effect_status,
            projection_status=record.projection_status,
        ) for record in records)

    def activity_events(self, page=None) -> tuple[AgentActivityEventItem, ...]:
        page = page or self._snapshot()
        main = self._session_ref(page.main_id, relation="parent")
        events = [event for session_id in page.sessions for event in self.events.replay(session_id)]
        events.sort(key=lambda event: (event.created_at, event.session_id, event.seq, event.event_id))
        return tuple(self._event(page, event, main) for event in events)

    def _event(self, page, event, main):
        session_id = event.session_id
        binding = self._event_links(page, event)
        chain_id = _optional_str(page.sessions[session_id].get("chain_id"))
        links = ()
        if binding is not None:
            source, links = binding
            chain_id = source or chain_id
        return AgentActivityEventItem(
            activity_id=event.event_id, at=event.created_at, seq=event.seq, event_type=event.event_type,
            session=self._session_ref(session_id, relation="context"), main=main,
            chain=self._chain_ref(page.chains.get(chain_id), relation="parent", identifier=chain_id),
            command_id=event.command_id, details=event_details(event) if binding is not None else {}, links=links,
        )

    def _event_links(self, page, event):
        identity = event_identity(event)
        if identity is None:
            return None
        record_id, proposal_id = identity
        record = page.records.get(record_id)
        links = []
        chain_id = None
        if record:
            if record.agent_session_id != event.session_id or proposal_id and proposal_id != record.proposal_id:
                return None
            chain_id = record.chain_id
            links.extend(self._links(page, record))
        elif proposal_id:
            revision, _ = self._proposal(proposal_id, page)
            if revision is not None:
                if revision.session_id != event.session_id:
                    return None
                chain_id = revision.chain_id
            links.append(self._proposal_ref(proposal_id, event.session_id, revision))
        self._append_event_target_link(links, event)
        self._append_event_entity_links(links, event, page.chains)
        return chain_id, tuple(links)

    def activity_hierarchy(self, page=None) -> AgentHierarchyNode | None:
        page = page or self._snapshot()
        return self._build_hierarchy(page) if page.main_id in page.sessions else None

    def entry(self, session_id: str, entry_id: str) -> AgentNavigationProjection:
        """Project one durable Agent message entry without parsing its prose."""

        entry = self.repository.get_entry(EntryRef(session_id, entry_id), unique=True)
        subject = self._ref(
            kind="agent_entry",
            identifier=entry.entry_id,
            label=f"Agent entry {entry.entry_id}",
            relation="context",
            available=True,
            href={
                "view": "agent",
                "session_id": session_id,
                "entry_id": entry.entry_id,
            },
        )
        links = self.entry_links(session_id, (entry,))[entry_id]
        if links is None:
            raise ValueError("Verify the entry identity and command before navigating")
        return AgentNavigationProjection(subject=subject, links=links, last_event_seq=self._last_event_seq(session_id))

    def entry_links(self, session_id: str, entries) -> dict[str, tuple[AgentNavigationRef, ...] | None]:
        """Group local messages by command. Ambiguous or inherited entries have no trusted links."""
        self.repository.get_metadata(session_id)
        requested = {}
        result = {}
        for entry in entries:
            key = entry.entry_id
            if entry.session_id != session_id or key in requested or key in result:
                requested.pop(key, None)
                result[key] = None
            elif command := _optional_str(entry.payload.get("command_id")):
                requested[key] = command
            else:
                result[key] = ()
        if not requested:
            return result
        commands = {command: [] for command in requested.values()}
        for record in self.operations.list_records():
            if record.agent_session_id == session_id and record.command_id in commands:
                commands[record.command_id].append(record)
        resolved = {}
        for command, records in commands.items():
            links = []
            try:
                for record in records:
                    self._append_record_links(links, record)
                resolved[command] = tuple(links)
            except (KeyError, ValueError):
                resolved[command] = None
        result.update((key, resolved[command]) for key, command in requested.items())
        return result

    def graph(
        self,
        *,
        run_id: str,
        node_ref: str | None,
        forest_node_key: str | None,
    ) -> AgentNavigationProjection:
        node_hash = self._node_hash(run_id, node_ref, forest_node_key)
        available = node_hash is not None
        subject = AgentNavigationRef(
            kind="graph_node",
            id=forest_node_key or node_ref or run_id,
            label=node_ref or forest_node_key or run_id,
            relation="context",
            available=available,
            href=self._graph_href(run_id, node_ref, forest_node_key),
            reason=None if available else "graph node is not present in this project",
        )
        if not available:
            return AgentNavigationProjection(
                subject=subject,
                links=(),
                last_event_seq=0,
            )
        links: list[AgentNavigationRef] = []
        for record in self.operations.list_records():
            if not self._record_matches_node(
                record,
                run_id=run_id,
                node_ref=node_ref,
                forest_node_key=forest_node_key,
                node_hash=node_hash,
            ):
                continue
            # Graph navigation starts from the source-side Chain session. Keep
            # this relation graph-scoped so operation/session projections do
            # not redundantly link to their own Agent session.
            self._append_unique(
                links,
                self._session_ref(record.agent_session_id, relation="source"),
            )
            self._append_record_links(links, record)
        # A fork is a durable graph relationship in its own right. It may be
        # created before an operation record exists (or remain after a failed
        # operation), so graph -> Agent navigation must not depend solely on
        # operation records.
        for fork in self._fork_records():
            if self._fork_matches_node(
                fork,
                run_id=run_id,
                node_ref=node_ref,
                forest_node_key=forest_node_key,
            ):
                self._append_fork_links(links, fork)
        return AgentNavigationProjection(
            subject=subject,
            links=tuple(links),
            last_event_seq=0,
        )

    def _build_hierarchy(self, page: ActivitySnapshot) -> AgentHierarchyNode:
        main_ref = self._session_ref(page.main_id, relation="context")
        main_status = page.sessions.get(page.main_id, {}).get("status")
        chain_sessions: dict[str, list[dict[str, Any]]] = {}
        for value in page.sessions.values():
            if value.get("role") != "chain":
                continue
            chain_id = _optional_str(value.get("chain_id"))
            if chain_id:
                chain_sessions.setdefault(chain_id, []).append(value)

        chain_records = page.chains
        chain_ids = set(chain_sessions) | set(chain_records)
        for record in chain_records.values():
            parent_chain_id = _optional_str(record.get("parent_chain_id"))
            if parent_chain_id:
                chain_ids.add(parent_chain_id)

        children_by_parent: dict[str, list[str]] = {}
        root_chain_ids: list[str] = []
        for chain_id in sorted(chain_ids):
            record = chain_records.get(chain_id)
            parent_chain_id = _optional_str(record.get("parent_chain_id")) if record else None
            if parent_chain_id and parent_chain_id in chain_ids:
                children_by_parent.setdefault(parent_chain_id, []).append(chain_id)
            else:
                root_chain_ids.append(chain_id)

        def chain_node(chain_id: str, visiting: frozenset[str] = frozenset()) -> AgentHierarchyNode:
            record = chain_records.get(chain_id)
            sessions = sorted(chain_sessions.get(chain_id, []), key=lambda value: str(value.get("session_id")))
            if record is not None:
                ref = self._chain_ref(record, relation="child", identifier=chain_id)
            else:
                session_for_href = _optional_str(sessions[0].get("session_id")) if sessions else None
                ref = self._ref(
                    kind="chain",
                    identifier=chain_id,
                    label=f"Chain {chain_id}",
                    relation="child",
                    available=bool(sessions),
                    href={
                        "view": "agent",
                        "chain_id": chain_id,
                        "session_id": session_for_href or "",
                    },
                    reason=None if sessions else "chain session is missing",
                )
            status = _optional_str(record.get("status")) if record else None
            if status is None and sessions:
                status = _optional_str(sessions[0].get("status"))

            child_nodes: list[AgentHierarchyNode] = [
                AgentHierarchyNode(
                    ref=self._session_ref(str(value["session_id"]), relation="child"),
                    status=_optional_str(value.get("status")),
                )
                for value in sessions
                if value.get("session_id")
            ]
            child_nodes.extend(self._operation_hierarchy(page, operation)
                               for operation in page.by_chain.get(chain_id, ()))

            if chain_id not in visiting:
                next_visiting = visiting | {chain_id}
                child_nodes.extend(
                    chain_node(child_id, next_visiting)
                    for child_id in children_by_parent.get(chain_id, [])
                    if child_id not in next_visiting
                )
            return AgentHierarchyNode(ref=ref, status=status, children=tuple(child_nodes))

        return AgentHierarchyNode(
            ref=main_ref,
            status=main_status,
            children=tuple(chain_node(chain_id) for chain_id in root_chain_ids),
        )

    def _operation_hierarchy(self, page, record: OperationRecord) -> AgentHierarchyNode:
        links = self._links(page, record)
        children = tuple(
            AgentHierarchyNode(ref=link, status=self._link_status(page, link))
            for link in links
            if link.kind not in {"operation", "chain", "agent_session"}
        )
        return AgentHierarchyNode(
            ref=self._operation_ref(record, relation="audit"),
            status=record.status,
            children=children,
        )

    def _link_status(self, page, link: AgentNavigationRef) -> str | None:
        if link.kind == "proposal":
            return self._proposal(link.id, page)[1]
        if link.kind == "fork":
            fork = self._try_get_fork(link.id)
            return _optional_str(fork.get("status")) if fork else None
        if link.kind == "run":
            try:
                run = require_run_root(str(self.project_root), link.id)
                manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
            except (WorkbenchAPIError, OSError, TypeError, ValueError):
                return None
            return _optional_str(manifest.get("status")) if isinstance(manifest, dict) else None
        if link.kind == "graph_node" and link.available:
            return "available"
        if link.kind == "diff" and link.available:
            return "available"
        return None

    def _append_record_links(self, links, record: OperationRecord, page=None):
        revision, _ = self._proposal(record.proposal_id, page)
        if revision is None or revision.session_id == record.agent_session_id:
            self._append_unique(links, self._proposal_ref(record.proposal_id, record.agent_session_id, revision))
        target = record.target
        source_run_id = str(target.get("run_id", ""))
        source_node_ref = _optional_str(target.get("node_ref"))
        source_forest_key = _optional_str(target.get("forest_node_key"))
        source_hash = _optional_str(target.get("node_hash"))
        source_navigation_key = self._navigation_forest_key(
            source_forest_key,
            source_hash,
            source_node_ref,
        )
        source_available = self._node_hash(
            source_run_id,
            source_node_ref,
            source_forest_key,
        ) is not None
        if source_run_id and source_node_ref:
            self._append_unique(
                links,
                self._ref(
                    kind="graph_node",
                    identifier=source_navigation_key or source_node_ref,
                    label=f"Source {source_node_ref}",
                    relation="source",
                    available=source_available,
                    href=self._graph_href(
                        source_run_id,
                        source_node_ref,
                        source_navigation_key,
                        node_hash=source_hash,
                    ),
                    reason=(
                        None
                        if source_available
                        else "source graph node is not present in this project"
                    ),
                ),
            )

        execution = record.execution
        child_run_id = _optional_str(record.outputs.get("target_run_id"))
        # The child session is a server-recorded execution binding, not a
        # client guess.  Keep it on the child-run navigation ref so the UI can
        # retain the output transcript while it moves to that exact run.
        child_session_id = _optional_str(execution.get("child_session_id"))
        if child_run_id:
            child_available = self._run_exists(child_run_id)
            self._append_unique(
                links,
                self._ref(
                    kind="run",
                    identifier=child_run_id,
                    label=f"Child run {child_run_id}",
                    relation="child",
                    available=child_available,
                    href={
                        "view": "graph",
                        "run_id": child_run_id,
                        **(
                            {"session_id": child_session_id}
                            if child_session_id
                            else {}
                        ),
                    },
                    reason=None if child_available else "child run is not present in this project",
                ),
            )

        fork_id = _optional_str(execution.get("fork_id"))
        if fork_id:
            fork = self._try_get_fork(fork_id)
            self._append_unique(
                links,
                self._ref(
                    kind="fork",
                    identifier=fork_id,
                    label=f"Fork {fork_id}",
                    relation="child",
                    available=fork is not None,
                    href={
                        "view": "graph",
                        "fork_id": fork_id,
                        "run_id": child_run_id or "",
                    },
                    reason=None if fork is not None else "fork record is missing",
                ),
            )

        child_chain_id = _optional_str(execution.get("child_chain_id"))
        if child_chain_id:
            chain = self._try_get_chain(child_chain_id) if page is None else page.chains.get(child_chain_id)
            self._append_unique(
                links,
                self._chain_ref(chain, relation="child", identifier=child_chain_id),
            )

        if child_session_id:
            self._append_unique(
                links,
                self._session_ref(child_session_id, relation="child"),
            )

        self._append_unique(
            links,
            self._operation_ref(record, relation="audit"),
        )
        diff = self._diff_ref(record)
        if diff is not None:
            self._append_unique(links, diff)

    def _append_event_target_link(
        self,
        links: list[AgentNavigationRef],
        event: AgentEvent,
    ) -> None:
        """Resolve a graph target from structured event facts when no record exists."""

        target = event.payload.get("target")
        target = target if isinstance(target, dict) else event.payload
        run_id = _optional_str(target.get("run_id") or target.get("source_run_id"))
        node_ref = _optional_str(target.get("node_ref") or target.get("source_node_ref"))
        forest_node_key = _optional_str(target.get("forest_node_key"))
        node_hash = _optional_str(target.get("node_hash"))
        if not run_id or not node_ref:
            return
        available = self._node_hash(run_id, node_ref, forest_node_key) is not None
        self._append_unique(
            links,
            self._ref(
                kind="graph_node",
                identifier=self._navigation_forest_key(forest_node_key, node_hash, node_ref)
                or node_ref,
                label=f"Source {node_ref}",
                relation="source",
                available=available,
                href=self._graph_href(
                    run_id,
                    node_ref,
                    forest_node_key,
                    node_hash=node_hash,
                ),
                reason=None if available else "source graph node is not present in this project",
            ),
        )

    def _append_event_entity_links(self, links, event: AgentEvent, chains):
        payload = event.payload
        fork_id = _optional_str(payload.get("fork_id"))
        if fork_id and self._try_get_fork(fork_id) is not None:
            self._append_unique(
                links,
                self._ref(
                    kind="fork",
                    identifier=fork_id,
                    label=f"Fork {fork_id}",
                    relation="child",
                    available=True,
                    href={"view": "graph", "fork_id": fork_id},
                ),
            )
        child_chain_id = _optional_str(payload.get("child_chain_id"))
        if child_chain_id:
            self._append_unique(
                links,
                self._chain_ref(
                    chains.get(child_chain_id),
                    relation="child",
                    identifier=child_chain_id,
                ),
            )
        child_session_id = _optional_str(payload.get("child_session_id"))
        if child_session_id:
            self._append_unique(links, self._session_ref(child_session_id, relation="child"))
        child_run_id = _optional_str(payload.get("target_run_id"))
        if child_run_id:
            available = self._run_exists(child_run_id)
            self._append_unique(
                links,
                self._ref(
                    kind="run",
                    identifier=child_run_id,
                    label=f"Child run {child_run_id}",
                    relation="child",
                    available=available,
                    href={"view": "graph", "run_id": child_run_id},
                    reason=None if available else "child run is not present in this project",
                ),
            )

    def _record_matches_node(
        self,
        record: OperationRecord,
        *,
        run_id: str,
        node_ref: str | None,
        forest_node_key: str | None,
        node_hash: str | None,
    ) -> bool:
        target = record.target
        target_run_id = str(target.get("run_id", ""))
        if target_run_id == run_id:
            if node_ref is not None and target.get("node_ref") != node_ref:
                return False
            target_hash = _optional_str(target.get("node_hash"))
            if forest_node_key is not None:
                if "::" in forest_node_key:
                    key_prefix, key_node_ref = forest_node_key.split("::", 1)
                    if key_node_ref != str(target.get("node_ref", "")):
                        return False
                    # The UI selector is node_hash::node_ref while durable
                    # operation targets intentionally persist node_hash.
                    # Keep accepting legacy run_id::node_ref selectors.
                    if key_prefix not in {run_id, target_hash}:
                        return False
                elif forest_node_key not in {
                    _optional_str(target.get("forest_node_key")),
                    target_hash,
                }:
                    return False
            return node_hash is None or target_hash == node_hash

        # A child graph node points back through the operation's durable
        # execution output. The child artifact has its own node hash and
        # forest key, so only the stable node ref is compared here; the
        # projector has already verified the child run/node exists locally.
        child_run_id = _optional_str(record.outputs.get("target_run_id"))
        if child_run_id != run_id:
            return False
        return node_ref is None or target.get("node_ref") == node_ref

    def _record_touches_session(self, record: OperationRecord, session_id: str) -> bool:
        return record.agent_session_id == session_id or record.execution.get(
            "child_session_id"
        ) == session_id

    def _fork_matches_node(
        self,
        fork: dict[str, Any],
        *,
        run_id: str,
        node_ref: str | None,
        forest_node_key: str | None,
    ) -> bool:
        chain_id = _optional_str(fork.get("source_chain_id"))
        source_node_ref = _optional_str(fork.get("source_node_ref"))
        child_chain_id = _optional_str(fork.get("child_chain_id"))
        chain = self._try_get_chain(child_chain_id) if child_chain_id else None
        source_chain = self._try_get_chain(chain_id) if chain_id else None
        chain = chain or source_chain
        source_run_id = _optional_str(chain.get("source_run_id")) if chain else None
        if source_run_id != run_id or (node_ref and source_node_ref != node_ref):
            return False
        if forest_node_key and "::" in forest_node_key:
            key_prefix, forest_node_ref = forest_node_key.split("::", 1)
            if forest_node_ref != source_node_ref:
                return False
            if key_prefix != run_id and self._node_hash(
                run_id,
                source_node_ref,
                forest_node_key,
            ) is None:
                return False
        return bool(source_node_ref)

    def _append_fork_links(
        self,
        links: list[AgentNavigationRef],
        fork: dict[str, Any],
    ) -> None:
        fork_id = _optional_str(fork.get("fork_id"))
        if not fork_id:
            return
        child_chain_id = _optional_str(fork.get("child_chain_id"))
        child_session_id = _optional_str(
            fork.get("child_session_id") or fork.get("child_agent_id")
        )
        child_chain = self._try_get_chain(child_chain_id) if child_chain_id else None
        child_run_id = _optional_str(child_chain.get("active_head_run_id")) if child_chain else None
        self._append_unique(
            links,
            self._ref(
                kind="fork",
                identifier=fork_id,
                label=f"Fork {fork_id}",
                relation="child",
                available=True,
                href={
                    "view": "graph",
                    "fork_id": fork_id,
                    "run_id": child_run_id or "",
                },
            ),
        )
        if child_run_id:
            available = self._run_exists(child_run_id)
            self._append_unique(
                links,
                self._ref(
                    kind="run",
                    identifier=child_run_id,
                    label=f"Child run {child_run_id}",
                    relation="child",
                    available=available,
                    href={"view": "graph", "run_id": child_run_id},
                    reason=None if available else "child run is not present in this project",
                ),
            )
        if child_chain_id:
            self._append_unique(
                links,
                self._chain_ref(
                    child_chain,
                    relation="child",
                    identifier=child_chain_id,
                ),
            )
        if child_session_id:
            self._append_unique(
                links,
                self._session_ref(child_session_id, relation="child"),
            )

    def _session_ref(self, session_id: str, *, relation: str) -> AgentNavigationRef:
        available = self._session_exists(session_id)
        return self._ref(
            kind="agent_session",
            identifier=session_id,
            label=f"Agent {session_id}",
            relation=relation,
            available=available,
            href={"view": "agent", "session_id": session_id},
            reason=None if available else "Agent session is missing",
        )

    def _operation_ref(self, record: OperationRecord, *, relation: str) -> AgentNavigationRef:
        return self._ref(
            kind="operation",
            identifier=record.record_id,
            label=f"{record.operation_id} · {record.status}",
            relation=relation,
            available=True,
            href={
                "view": "agent",
                "session_id": record.agent_session_id,
                "operation_record_id": record.record_id,
            },
        )

    def _proposal_ref(self, proposal_id, session_id, revision) -> AgentNavigationRef:
        available = revision is not None
        return self._ref(
            kind="proposal",
            identifier=proposal_id,
            label=f"Proposal {proposal_id}",
            relation="audit",
            available=available,
            href={
                "view": "agent",
                "session_id": session_id,
                "proposal_id": proposal_id,
            },
            reason=None if available else "proposal record is missing",
        )

    def _diff_ref(self, record: OperationRecord) -> AgentNavigationRef | None:
        if record.diff_ref is None:
            return None
        kind = _optional_str(record.diff_ref.get("kind")) or "operation"
        return self._ref(
            kind="diff",
            identifier=record.record_id,
            label=f"Diff · {kind}",
            relation="result",
            available=True,
            href={
                "view": "agent",
                "session_id": record.agent_session_id,
                "operation_record_id": record.record_id,
                "diff": "1",
            },
        )

    def _chain_ref(
        self,
        chain: dict[str, Any] | None,
        *,
        relation: str,
        identifier: str | None = None,
    ) -> AgentNavigationRef:
        chain_id = identifier or (str(chain.get("chain_id")) if chain else "")
        available = chain is not None
        child_session_id = _optional_str(chain.get("child_session_id")) if chain else None
        href = {"view": "agent", "chain_id": chain_id}
        if child_session_id:
            href["session_id"] = child_session_id
        return self._ref(
            kind="chain",
            identifier=chain_id,
            label=f"Chain {chain_id}",
            relation=relation,
            available=available,
            href=href,
            reason=None if available else "chain record is missing",
        )

    def _ref(
        self,
        *,
        kind: NavigationKind,
        identifier: str,
        label: str,
        relation: NavigationRelation,
        available: bool,
        href: dict[str, str],
        reason: str | None = None,
    ) -> AgentNavigationRef:
        return AgentNavigationRef(
            kind=kind,
            id=identifier,
            label=label,
            relation=relation,
            available=available,
            href={key: value for key, value in href.items() if value},  # type: ignore[typeddict-item]
            reason=reason,
        )

    def _node_hash(
        self,
        run_id: str,
        node_ref: str | None,
        forest_node_key: str | None,
    ) -> str | None:
        key_hash: str | None = None
        if forest_node_key and "::" in forest_node_key:
            key_hash, forest_node_ref = forest_node_key.split("::", 1)
            # Both historical run_id::node_ref and the graph forest's
            # node_hash::node_ref selectors are valid typed references.
            if node_ref and forest_node_ref != node_ref:
                return None
        if not self._run_exists(run_id):
            return None
        path = self.project_root / "runs" / run_id / "node_index.json"
        try:
            index = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError, TypeError):
            return None
        candidates = [node_ref]
        if forest_node_key and "::" not in forest_node_key:
            candidates.append(forest_node_key)
        for candidate in candidates:
            if candidate and isinstance(index, dict) and candidate in index:
                value = index[candidate]
                if isinstance(value, dict) and value.get("node_hash"):
                    indexed_hash = str(value["node_hash"])
                    if key_hash and key_hash not in {indexed_hash, run_id}:
                        return None
                    return indexed_hash
        return None

    def _graph_href(
        self,
        run_id: str,
        node_ref: str | None,
        forest_node_key: str | None,
        *,
        node_hash: str | None = None,
    ) -> dict[str, str]:
        href = {
            "view": "graph",
            "run_id": run_id,
            "node_ref": node_ref or "",
            "forest_node_key": forest_node_key or "",
        }
        if node_hash:
            href["node_hash"] = node_hash
        return href

    @staticmethod
    def _navigation_forest_key(
        forest_node_key: str | None,
        node_hash: str | None,
        node_ref: str | None,
    ) -> str | None:
        """Project canonical durable keys into the browser's selector shape."""

        if forest_node_key and node_hash and node_ref and forest_node_key == node_hash:
            return f"{node_hash}::{node_ref}"
        return forest_node_key

    def _run_exists(self, run_id: str) -> bool:
        try:
            require_run_root(str(self.project_root), run_id)
        except WorkbenchAPIError:
            return False
        return True

    def _session_exists(self, session_id: str) -> bool:
        return bool(session_id) and Path(session_id).name == session_id and (
            self.workbench_root / "agent-sessions" / f"{session_id}.meta.json"
        ).is_file()

    def _try_get_chain(self, chain_id: str) -> dict[str, Any] | None:
        try:
            return self.chains.get(chain_id)
        except (KeyError, ValueError):
            return None

    def _try_get_fork(self, fork_id: str) -> dict[str, Any] | None:
        try:
            return self.forks.get(fork_id)
        except (KeyError, ValueError):
            return None

    def _fork_records(self) -> Iterable[dict[str, Any]]:
        for path in sorted((self.workbench_root / "forks").glob("*.json")):
            try:
                record = self.forks.get(path.stem)
            except (KeyError, ValueError):
                continue
            yield record

    def _proposal(self, proposal_id, page):
        if page is not None and proposal_id in page.proposals:
            return page.proposals[proposal_id]
        try:
            result = self.proposals.latest_revision_status(proposal_id)
        except (KeyError, ValueError):
            result = None, None
        if page is not None:
            page.proposals[proposal_id] = result
        return result

    def _last_event_seq(self, session_id: str) -> int:
        events = self.events.replay(session_id)
        return events[-1].seq if events else 0

    @staticmethod
    def _append_unique(
        links: list[AgentNavigationRef],
        candidate: AgentNavigationRef,
    ) -> None:
        key = (candidate.kind, candidate.id, candidate.relation)
        if any((item.kind, item.id, item.relation) == key for item in links):
            return
        links.append(candidate)


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    value = str(value)
    return value or None
