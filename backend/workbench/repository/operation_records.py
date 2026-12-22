"""Operation records: the durable record of a confirmed operation and its append-only store."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from .proposals import ProposalConfirmation
from ..jsonl_store import jsonl_writer
from ..native_research_runtime import contract, latest
from ..contracts.common.errors import OperationClaimConflict, OperationRecordTransitionError


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


FINAL_RECORD_STATES = frozenset(contract()["final"])
TERMINAL = frozenset(contract()["terminal"])
UNSUCCESSFUL = frozenset(contract()["unsuccessful"])
_TRANSITIONS = {state: frozenset(values) for state, values in contract()["transitions"].items()}
ACTIVE = frozenset(_TRANSITIONS)
RECOVERABLE = frozenset(contract()["recoverable"])


@dataclass(frozen=True)
class OperationRecord:
    record_id: str
    operation_id: str
    operation_version: str
    proposal_id: str
    proposal_revision: int
    proposal_fingerprint: str
    agent_session_id: str
    chain_id: str
    command_id: str | None
    target: dict[str, Any]
    preconditions: dict[str, Any]
    actor_type: str
    status: str
    confirmation: dict[str, Any]
    execution: dict[str, Any] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    diff_ref: dict[str, Any] | None = None
    verification: dict[str, Any] = field(default_factory=dict)
    error: dict[str, Any] | None = None
    changes: dict[str, Any] = field(default_factory=dict)
    effect_status: str = "pending"
    projection_status: str = "pending"
    created_at: str = ""
    updated_at: str = ""
    workflow_id: str | None = None
    workflow_confirmation_id: str | None = None
    workflow_step_id: str | None = None
    workflow_plan_fingerprint: str | None = None
    confirmation_mode: str | None = None

    def matches_review(self, review) -> bool:
        from ..research_contracts import same_request

        return (review.proposal_id == self.proposal_id and review.revision == self.proposal_revision
                and review.fingerprint == self.proposal_fingerprint and review.operation_id == self.operation_id
                and review.operation_version == self.operation_version and review.session_id == self.agent_session_id
                and review.chain_id == self.chain_id and same_request(review.target, self.target)
                and same_request(review.preconditions, self.preconditions) and same_request(review.changes, self.changes))

    def matches_confirmation(self, confirmation: ProposalConfirmation) -> bool:
        from ..research_contracts import same_request

        return (confirmation.status == "confirmed" and confirmation.actor_type == self.actor_type
                and self.matches_review(confirmation) and same_request(confirmation.to_dict(), self.confirmation))

    def require_verified_result(self, proposal):
        if not proposal.has_valid_fingerprint() or not self.matches_review(proposal):
            raise ValueError("executed_request_changed")
        if completed_steps(self) is None or self.verification.get("passed") is not True:
            raise ValueError("operation_not_completed_and_verified")

    def to_dict(self) -> dict[str, Any]:
        return {"record_type": "state", **vars(self)}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "OperationRecord":
        return cls(
            record_id=str(value["record_id"]),
            operation_id=str(value["operation_id"]),
            operation_version=str(value["operation_version"]),
            proposal_id=str(value["proposal_id"]),
            proposal_revision=int(value["proposal_revision"]),
            proposal_fingerprint=str(value["proposal_fingerprint"]),
            agent_session_id=str(value["agent_session_id"]),
            chain_id=str(value["chain_id"]),
            command_id=value.get("command_id"),
            target=dict(value.get("target") or {}),
            preconditions=dict(value.get("preconditions") or {}),
            actor_type=str(value["actor_type"]),
            status=str(value["status"]),
            confirmation=dict(value.get("confirmation") or {}),
            execution=dict(value.get("execution") or {}),
            outputs=dict(value.get("outputs") or {}),
            diff_ref=dict(value["diff_ref"]) if value.get("diff_ref") else None,
            verification=dict(value.get("verification") or {}),
            error=dict(value["error"]) if value.get("error") else None,
            changes=dict(value.get("changes") or {}),
            effect_status=str(value.get("effect_status") or "pending"),
            projection_status=str(value.get("projection_status") or "pending"),
            created_at=str(value["created_at"]),
            updated_at=str(value["updated_at"]),
            workflow_id=value.get("workflow_id"),
            workflow_confirmation_id=value.get("workflow_confirmation_id"),
            workflow_step_id=value.get("workflow_step_id"),
            workflow_plan_fingerprint=value.get("workflow_plan_fingerprint"),
            confirmation_mode=value.get("confirmation_mode"),
        )


def workflow_step_states(outputs):
    """Index both historical arrays and keyed checkpoints without trusting their shape."""
    state = outputs.get("workflow_state") if isinstance(outputs, Mapping) else None
    steps = state.get("steps") if isinstance(state, Mapping) else None
    if isinstance(steps, list):
        return {s["step_id"]: s for s in steps if isinstance(s, Mapping) and isinstance(s.get("step_id"), str)}
    return steps if isinstance(steps, Mapping) else {}


def _reader(record):
    return record.get if isinstance(record, Mapping) else lambda key, default=None: getattr(record, key, default)


def result_conflict(record):
    """Accept an absent legacy marker, never an explicit failed or malformed one."""
    get = _reader(record)
    verification = get("verification", {})
    return (get("status", "completed") != "completed" or bool(get("error"))
            or get("executed", True) is not True or not isinstance(verification, Mapping)
            or verification.get("passed", True) is not True)


def completed_steps(record):
    """An empty mapping is a non-workflow completion. None withholds inconsistent evidence."""
    get = _reader(record)
    outputs = get("outputs", {})
    nested = get("operation")
    if (get("status") is None or result_conflict(record) or not isinstance(outputs, Mapping)
            or isinstance(nested, Mapping) and result_conflict(nested)):
        return None
    if "workflow_state" not in outputs:
        return {}
    state = outputs["workflow_state"]
    if not isinstance(state, Mapping) or result_conflict(state) or result_conflict(outputs):
        return None
    for outer, inner in (("workflow_id", "workflow_id"), ("workflow_plan_fingerprint", "plan_fingerprint")):
        if outer in outputs and inner in state and outputs[outer] != state[inner]:
            return None
    raw = state.get("steps", {})
    steps = workflow_step_states(outputs)
    if not isinstance(raw, (list, Mapping)) or len(steps) != len(raw):
        return None
    for key, step in steps.items():
        if (not isinstance(key, str) or not key or not isinstance(step, Mapping) or step.get("step_id", key) != key
                or result_conflict(step)):
            return None
    return steps


def _artifact_ids(row):
    ids = row.get("artifact_ids") if isinstance(row, Mapping) else None
    return [item for item in ids if isinstance(item, str) and item] if isinstance(ids, list) else []


def operation_artifact_ids(record):
    rows = workflow_step_states(record.outputs)
    return list(dict.fromkeys(key for row in (record.outputs, *rows.values()) for key in _artifact_ids(row)))


def operation_evidence(record):
    """Return eligible steps and addresses together, binding each child to its recorded owner."""
    from ..services.pinned_run_directory import valid_project_run_id

    owner = record.target.get("run_id")
    steps = completed_steps(record)
    if steps is None or not valid_project_run_id(owner):
        return None, dict.fromkeys(operation_artifact_ids(record))
    sources = {key: (owner, key) for key in _artifact_ids(record.outputs)}
    for step in steps.values():
        emitted = dict.fromkeys(_artifact_ids(step))
        if step.get("status") != "completed":
            sources.update(emitted)
            continue
        for item in emitted:
            sources.setdefault(item, (owner, item))
        branches = step.get("model_branches")
        for branch in branches if isinstance(branches, list) else ():
            run = branch.get("run_id") if isinstance(branch, Mapping) else None
            if not valid_project_run_id(run):
                continue
            for item in _artifact_ids(branch):
                key = f"{run}:{item}"
                if key in emitted and sources.get(key):
                    sources[key] = (run, item)
    return steps, sources


def merge_execution(current: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    """Apply a partial update without replacing approval, plan or previously bound effects."""
    from ..research_contracts import same_request

    for key in ("confirmed_plan", "workflow_id", "workflow_plan_fingerprint", "workflow_step_count",
                "approval_id", "execution_key", "workflow_bindings"):
        if key in current and key in updates and current[key] is not updates[key] and not same_request(updates[key], current[key]):
            label = "confirmed plan snapshot" if key == "confirmed_plan" else key
            raise OperationRecordTransitionError(f"cannot replace the {label}")
    merged = {**current, **updates}
    if "bindings" in updates:
        existing = current.get("bindings") or {}
        incoming = updates["bindings"]
        if not isinstance(incoming, dict) or any(key in incoming and not same_request(incoming[key], value)
                                                 for key, value in existing.items()):
            raise OperationRecordTransitionError("cannot replace an existing effect binding")
        merged["bindings"] = {**existing, **incoming}
    return merged


class OperationRecordStore:
    """Persist lifecycle states without overwriting completed history."""

    def __init__(self, root: Path | str, *, create: bool = True) -> None:
        self.root = Path(root)
        self.records_dir = self.root / "operation-records"
        if create:
            self.records_dir.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()

    def for_confirmation(self, confirmation):
        record_id = self.record_id_for(confirmation)
        return self.get(record_id) if self._path(record_id).is_file() else None

    def create_pending(
        self,
        confirmation: ProposalConfirmation,
        *,
        command_id: str | None = None,
        workflow_authorization: dict[str, str] | None = None,
        confirmed_plan: dict[str, Any] | None = None,
    ) -> OperationRecord:
        record_id = self.record_id_for(confirmation)
        path = self._path(record_id)
        with self._lock, jsonl_writer(path) as publish:
            if path.exists():
                return self.get(record_id)
            now = _now()
            record = OperationRecord(
                record_id=record_id,
                operation_id=confirmation.operation_id,
                operation_version=confirmation.operation_version,
                proposal_id=confirmation.proposal_id,
                proposal_revision=confirmation.revision,
                proposal_fingerprint=confirmation.fingerprint,
                agent_session_id=confirmation.session_id,
                chain_id=confirmation.chain_id,
                command_id=command_id or confirmation.command_id,
                target=confirmation.target,
                preconditions=confirmation.preconditions,
                actor_type=confirmation.actor_type,
                status="pending",
                confirmation=confirmation.to_dict(),
                execution={"confirmed_plan": confirmed_plan} if confirmed_plan is not None else {},
                changes=dict(getattr(confirmation, "changes", {}) or {}),
                workflow_id=(workflow_authorization or {}).get("workflow_id"),
                workflow_confirmation_id=(workflow_authorization or {}).get(
                    "workflow_confirmation_id"
                ),
                workflow_step_id=(workflow_authorization or {}).get("workflow_step_id"),
                workflow_plan_fingerprint=(workflow_authorization or {}).get(
                    "workflow_plan_fingerprint"
                ),
                confirmation_mode=(workflow_authorization or {}).get("confirmation_mode"),
                created_at=now,
                updated_at=now,
            )
            publish(record.to_dict())
            return record

    def bind_risk_authorization(
        self,
        record_id: str,
        authorization_id: str,
    ) -> OperationRecord:
        """Durably bind a high-risk grant before its token is consumed."""

        if not authorization_id:
            raise ValueError("authorization_id is required")
        with self._lock, jsonl_writer(self._path(record_id)) as publish:
            current = self.get(record_id)
            existing = current.execution.get("risk_authorization_id")
            if existing is not None and existing != authorization_id:
                if current.execution.get("execution_key") is not None:
                    raise OperationRecordTransitionError(
                        f"operation already has another risk authorization: {record_id}"
                    )
            if existing == authorization_id:
                return current
            execution = dict(current.execution, risk_authorization_id=authorization_id)
            return self._transition(publish, current, current.status, execution=execution)

    @staticmethod
    def _pending(current, expected):
        return current == expected and current.status == "pending" and current.execution.get("execution_key") is None

    @contextmanager
    def pending_permit(self, expected: OperationRecord, **bindings):
        """Serialize a short preparation write with claims and terminal decisions."""
        with self._lock, jsonl_writer(self._path(expected.record_id)) as publish:
            current = self.get(expected.record_id)
            if not self._pending(current, expected):
                raise OperationClaimConflict("The operation is no longer awaiting preparation.")

            staged = []
            prepared = self._bind_pending(staged.append, current, expected, bindings)
            yield prepared
            if staged:
                publish(staged[0])

    def bind_pending(self, expected: OperationRecord, **bindings) -> OperationRecord:
        with self._lock, jsonl_writer(self._path(expected.record_id)) as publish:
            return self._bind_pending(publish, self.get(expected.record_id), expected, bindings)

    def _bind_pending(self, publish, current, expected, bindings):
        from ..research_contracts import same_request

        missing = bindings.keys() - current.execution.keys()
        if not all(same_request(current.execution[key], bindings[key]) for key in bindings.keys() - missing):
            raise OperationClaimConflict("A different execution binding is already recorded.")
        if not missing:
            return current
        if not self._pending(current, expected):
            raise OperationClaimConflict("Reload the operation before adding execution bindings.")
        return self._transition(publish, current, current.status, execution={**current.execution, **bindings})

    def fail_pending(self, expected: OperationRecord, error: dict) -> tuple[OperationRecord, bool]:
        """Reject only the unchanged request before any worker has claimed it."""
        with self._lock, jsonl_writer(self._path(expected.record_id)) as publish:
            current = self.get(expected.record_id)
            if not self._pending(current, expected):
                return current, False
            return self._transition(publish, current, "failed", error=error), True

    def claim_execution(
        self,
        record_id: str,
        *,
        execution_key: str,
        lease_owner: str,
        lease_seconds: int = 300,
    ) -> OperationRecord:
        """Claim one operation execution idempotently under the store lock."""


        if not execution_key or not lease_owner:
            raise ValueError("execution_key and lease_owner are required")
        with self._lock, jsonl_writer(self._path(record_id)) as publish:
            current = self.get(record_id)
            if current.status in TERMINAL:
                raise OperationClaimConflict(
                    f"terminal operation cannot be claimed: {record_id}"
                )
            existing_key = current.execution.get("execution_key")
            if existing_key is not None:
                if existing_key != execution_key:
                    raise OperationClaimConflict(f"operation already claimed by execution key: {existing_key}")
                owner = current.execution.get("claim_owner")
                if owner == lease_owner:
                    return current
                if owner and current.status != "recovering":
                    raise OperationClaimConflict(f"operation is already owned by {owner}")
            now = datetime.now(timezone.utc)
            execution = dict(current.execution, execution_key=execution_key, claim_owner=lease_owner,
                             claimed_at=now.isoformat(), lease_expires_at=(now + timedelta(seconds=lease_seconds)).isoformat())
            if existing_key is None:
                execution["bindings"] = {}
            status = current.status if existing_key is not None else "submitted"
            return self._transition(publish, current, status, execution=execution)

    def bind_effect(
        self,
        record_id: str,
        *,
        execution_key: str,
        bindings: dict[str, str],
    ) -> OperationRecord:
        """Persist effect ids only after verifying the claimed execution key."""


        with self._lock, jsonl_writer(self._path(record_id)) as publish:
            current = self.get(record_id)
            if current.execution.get("execution_key") != execution_key:
                raise OperationClaimConflict(
                    f"effect binding does not match execution key: {record_id}"
                )
            existing = dict(current.execution.get("bindings") or {})
            for key, value in bindings.items():
                if key in existing and existing[key] != value:
                    raise OperationClaimConflict(
                        f"effect binding already exists for {key}: {record_id}"
                    )
            existing.update({str(key): str(value) for key, value in bindings.items()})
            if current.execution.get("bindings") == existing:
                return current
            return self._transition(publish, current, current.status, execution=dict(current.execution, bindings=existing))

    def append_status(
        self,
        record_id: str,
        status: str,
        *,
        execution: dict[str, Any] | None = None,
        outputs: dict[str, Any] | None = None,
        diff_ref: dict[str, Any] | None = None,
        verification: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
        effect_status: str | None = None,
        projection_status: str | None = None,
    ) -> OperationRecord:
        with self._lock, jsonl_writer(self._path(record_id)) as publish:
            current = self.get(record_id)
            return self._transition(publish, current, status, execution=execution, outputs=outputs, diff_ref=diff_ref,
                                    verification=verification, error=error, effect_status=effect_status,
                                    projection_status=projection_status)

    @staticmethod
    def _transition(publish, current, status, **payload):
        changes = {key: value for key, value in payload.items() if value is not None}
        if "execution" in changes:
            changes["execution"] = merge_execution(current.execution, changes["execution"])
        if status == current.status:
            from ..research_contracts import same_request

            if all(same_request(getattr(current, key), value) for key, value in changes.items()):
                return current
        if status != current.status and status not in _TRANSITIONS.get(current.status, ()):
            raise OperationRecordTransitionError(f"invalid operation record transition: {current.status} -> {status}")
        updated = replace(current, status=status, updated_at=_now(), **changes)
        if updated != current:
            publish(updated.to_dict())
        return updated

    def get(self, record_id: str) -> OperationRecord:
        row, _ = latest(self._path(record_id), "state")
        if row is None:
            raise KeyError(f"unknown operation record: {record_id}")
        if row.get("record_id") != record_id:
            raise ValueError("The operation record identity does not match its journal.")
        return OperationRecord.from_dict(row)

    def list_records(self) -> list[OperationRecord]:
        with self._lock:
            return [self.get(path.stem) for path in sorted(self.records_dir.glob("oprec_*.jsonl"))]

    def _path(self, record_id: str) -> Path:
        if not record_id or Path(record_id).name != record_id:
            raise ValueError("record_id must be path-safe")
        return self.records_dir / f"{record_id}.jsonl"

    @staticmethod
    def record_id_for(confirmation) -> str:
        identity = {
            "operation_id": confirmation.operation_id,
            "proposal_id": confirmation.proposal_id,
            "proposal_revision": confirmation.revision,
            "proposal_fingerprint": confirmation.fingerprint,
            "active_head_run_id": confirmation.preconditions.get("active_head_run_id"),
        }
        encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return f"oprec_{hashlib.sha256(encoded).hexdigest()[:24]}"
