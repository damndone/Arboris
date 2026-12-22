"""Durable chain/fork provenance and the request-independent rerun seam."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import Any, Awaitable, Callable
from uuid import uuid4

from ..artifacts import write_json
from ..jsonl_store import read_identified_document

from ..lineage.run_family import legacy_family_anchor, resolve_run_family  # noqa: F401


class ChainHeadConflict(ValueError):
    """The caller supplied a head that differs from the durable chain head."""


class ChainHeadUnavailable(ValueError):
    """A managed chain does not currently have a usable active head."""


def ensure_chain_root(
    workbench_root: Path | str,
    *,
    runs_root: Path | str,
    chain_id: str,
    active_head_run_id: str,
    agent_session_id: str,
) -> dict[str, Any]:
    """Create or validate the managed record for a Chain Agent session."""

    store = ChainStore(workbench_root)
    try:
        store.resolve_active_head(
            chain_id,
            requested_active_head_run_id=active_head_run_id,
        )
        return store.get(chain_id)
    except KeyError:
        return store.create_root(
            chain_id=chain_id,
            run_family_id=resolve_run_family(
                Path(runs_root).parent, active_head_run_id
            ).run_family_id,
            active_head_run_id=active_head_run_id,
            agent_session_id=agent_session_id,
        )


def session_owns_chain(repository, *, session_id: str, chain_id: str) -> bool:
    """Check persisted session ownership at proposal and HTTP boundaries."""
    metadata = repository.get_metadata(session_id)
    if metadata.get("role") == "chain":
        return metadata.get("chain_id") == chain_id
    if metadata.get("role") == "main":
        try:
            return ChainStore(repository.root, create=False).get(chain_id).get("agent_session_id") == session_id
        except KeyError:
            return False
    return False


@dataclass(frozen=True)
class RerunExecutionRequest:
    operation_id: str
    operation_version: str
    operation_record_id: str
    proposal_id: str
    source_chain_id: str
    source_session_id: str
    source_run_id: str
    source_node_ref: str
    context_version: str
    context_fingerprint: str
    owner_run_id: str
    op_node_id: str
    node_hash: str
    forest_node_key: str
    owner_resolution: str
    active_head_run_id: str
    changes: dict[str, Any]
    fork_id: str
    child_chain_id: str
    child_session_id: str
    execution_key: str = ""
    confirmed_payload_hash: str = ""
    executed_proposal_payload_hash: str = ""
    plan_hash: str = ""
    canonical_patch_hash: str = ""
    rerun_input_fingerprint: str = ""

    @classmethod
    def from_record(cls, record, execution, execution_key):
        conditions, target = record.preconditions, record.target
        run, node = str(target["run_id"]), str(target["node_ref"])
        return cls(
            operation_id=record.operation_id, operation_version=record.operation_version,
            operation_record_id=record.record_id, proposal_id=record.proposal_id,
            source_chain_id=record.chain_id, source_session_id=record.agent_session_id,
            source_run_id=run, source_node_ref=node, owner_run_id=run, op_node_id=node,
            node_hash=str(target["node_hash"]), forest_node_key=str(target["forest_node_key"]),
            context_version=str(conditions["context_version"]), context_fingerprint=str(conditions["context_fingerprint"]),
            owner_resolution=str(conditions["owner_resolution"]), active_head_run_id=execution["active_head_run_id"],
            changes=dict(record.changes), fork_id=execution["fork_id"], child_chain_id=execution["child_chain_id"],
            child_session_id=execution["child_session_id"], execution_key=execution_key,
            executed_proposal_payload_hash=execution.get("executed_proposal_payload_hash") or "",
            **{key: str(conditions.get(key) or "") for key in _REVIEW_HASHES},
        )

    def workbench_context(self):
        """Bind dispatch and recovery to the same public identifiers without copying the model patch."""
        context = {key: getattr(self, key) for key in (
            "operation_id", "operation_version", "operation_record_id", "proposal_id", "source_chain_id",
            "source_session_id", "source_run_id", "source_node_ref", "context_version", "context_fingerprint",
            "owner_run_id", "op_node_id", "node_hash", "forest_node_key", "owner_resolution", "active_head_run_id",
            "fork_id", "child_chain_id", "child_session_id",
        )}
        for key in (*_REVIEW_HASHES, "execution_key", "executed_proposal_payload_hash"):
            if value := getattr(self, key):
                context[key] = value
        return context


_REVIEW_HASHES = ("confirmed_payload_hash", "plan_hash", "canonical_patch_hash", "rerun_input_fingerprint")


@dataclass(frozen=True)
class RerunExecutionResult:
    target_run_id: str
    outputs: dict[str, Any] = field(default_factory=dict)
    diff_ref: dict[str, Any] | None = None
    verification: dict[str, Any] = field(default_factory=dict)


RerunExecutor = Callable[
    [RerunExecutionRequest],
    RerunExecutionResult | Awaitable[RerunExecutionResult],
]


class _JsonRecordStore:
    identity_key: str

    def __init__(self, root: Path | str, directory: str, *, create: bool = True) -> None:
        self.root = Path(root)
        self.directory = self.root / directory
        if create:
            self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()

    def _path(self, record_id: str) -> Path:
        if not record_id or Path(record_id).name != record_id:
            raise ValueError("record id must be a non-empty path-safe identifier")
        return self.directory / f"{record_id}.json"

    def get(self, record_id: str) -> dict[str, Any]:
        with self._lock:
            try:
                return read_identified_document(self._path(record_id), self.identity_key, record_id)
            except FileNotFoundError as exc:
                raise KeyError(f"unknown record: {record_id}") from exc

    def list_records(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self.get(path.stem) for path in sorted(self.directory.glob("*.json"))]

    def _create(self, record_id: str, value: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            path = self._path(record_id)
            if path.exists():
                raise ValueError(f"record already exists: {record_id}")
            write_json(path, value)
            return dict(value)

    def _update(self, record_id: str, **changes: Any) -> dict[str, Any]:
        with self._lock:
            value = self.get(record_id)
            value.update(changes)
            write_json(self._path(record_id), value)
            return dict(value)


class ChainStore(_JsonRecordStore):
    """Project-local authoritative records for managed analysis chains."""

    identity_key = "chain_id"

    def __init__(self, root: Path | str, *, create: bool = True) -> None:
        super().__init__(root, "chains", create=create)

    @staticmethod
    def active_head(row, session_id):
        if row.get("status") == "active" and row.get("agent_session_id") == session_id:
            head = row.get("active_head_run_id")
            return head if isinstance(head, str) and head else None
        return None

    def unique_active_chain(self, session_id, run_id):
        if not run_id:
            return None
        matches = [row["chain_id"] for row in self.list_records() if self.active_head(row, session_id) == run_id]
        return matches[0] if len(matches) == 1 else None

    def create_root(
        self,
        *,
        chain_id: str,
        run_family_id: str,
        active_head_run_id: str,
        agent_session_id: str,
    ) -> dict[str, Any]:
        """Create the first managed record for a legacy-backed Chain session."""

        return self._create(
            chain_id,
            {
                "schema_version": "chain.v1",
                "chain_id": chain_id,
                "run_family_id": run_family_id,
                "parent_chain_id": None,
                "source_run_id": active_head_run_id,
                "source_node_ref": None,
                "fork_id": None,
                "agent_session_id": agent_session_id,
                "active_head_run_id": active_head_run_id,
                "status": "active",
            },
        )

    def resolve_active_head(
        self,
        chain_id: str,
        *,
        requested_active_head_run_id: str | None = None,
    ) -> str:
        """Read the durable head and optionally compare a caller's expectation."""

        record = self.get(chain_id)
        active_head = record.get("active_head_run_id")
        if not isinstance(active_head, str) or not active_head:
            raise ChainHeadUnavailable(f"chain has no active head: {chain_id}")
        if (
            requested_active_head_run_id is not None
            and requested_active_head_run_id != active_head
        ):
            raise ChainHeadConflict(
                f"active head mismatch for {chain_id}: "
                f"expected {active_head}, received {requested_active_head_run_id}. "
                f"The head moved after you read it, so your address is stale: read the node again "
                f"(inspect_node_context or inspect_data_schema) and resend this call with its "
                f"active_head_run_id {active_head}, context_version and context_fingerprint, unchanged."
            )
        return active_head

    def create_child(
        self,
        *,
        child_chain_id: str,
        source_chain_id: str,
        run_family_id: str,
        source_run_id: str,
        source_node_ref: str,
        fork_id: str,
        child_session_id: str,
    ) -> dict[str, Any]:
        return self._create(
            child_chain_id,
            {
                "schema_version": "chain.v1",
                "chain_id": child_chain_id,
                "run_family_id": run_family_id,
                "parent_chain_id": source_chain_id,
                "source_run_id": source_run_id,
                "source_node_ref": source_node_ref,
                "fork_id": fork_id,
                "child_session_id": child_session_id,
                "active_head_run_id": None,
                "status": "pending",
            },
        )

    def activate(self, chain_id: str, *, active_head_run_id: str) -> dict[str, Any]:
        return self._update(
            chain_id,
            active_head_run_id=active_head_run_id,
            status="active",
        )

    def fail(self, chain_id: str, *, error: dict[str, Any]) -> dict[str, Any]:
        return self._update(chain_id, status="failed", error=dict(error))


class ForkStore(_JsonRecordStore):
    """Project-local graph/session fork identity records."""

    identity_key = "fork_id"

    def __init__(self, root: Path | str, *, create: bool = True) -> None:
        super().__init__(root, "forks", create=create)

    def create(
        self,
        *,
        fork_id: str | None = None,
        source_chain_id: str,
        source_node_ref: str,
        source_session_id: str,
        source_session_entry_id: str,
        inherited_context_fingerprint: str,
        child_chain_id: str,
        child_session_id: str,
    ) -> dict[str, Any]:
        fork_id = fork_id or f"fork_{uuid4().hex}"
        return self._create(
            fork_id,
            {
                "schema_version": "fork.v1",
                "fork_id": fork_id,
                "source_chain_id": source_chain_id,
                "source_node_ref": source_node_ref,
                "source_session_id": source_session_id,
                "source_session_entry_id": source_session_entry_id,
                "inherited_context_fingerprint": inherited_context_fingerprint,
                "child_chain_id": child_chain_id,
                "child_agent_id": child_session_id,
                "child_session_id": child_session_id,
                "graph_fork_node_id": f"fork:{fork_id}",
                "status": "planning",
            },
        )

    def activate(self, fork_id: str) -> dict[str, Any]:
        return self._update(fork_id, status="active")

    def fail(self, fork_id: str, *, error: dict[str, Any]) -> dict[str, Any]:
        return self._update(fork_id, status="failed", error=dict(error))
