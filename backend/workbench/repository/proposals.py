"""Immutable proposal revisions and confirmation gates."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Iterable
from uuid import uuid4

from ..native_research_runtime import latest as journal_latest
from ..jsonl_store import exclusive_jsonl_lock, append_jsonl_atomic, iter_jsonl
from ..identity.business_identity import identity_value


HUMAN_REVIEWERS = frozenset({"user", "human_ui", "human_cli"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProposalError(RuntimeError):
    """Base class for proposal lifecycle failures."""


class ProposalConfirmationError(ProposalError):
    """The requested proposal revision cannot be confirmed."""


class ProposalStaleError(ProposalError):
    """The proposal preconditions changed before confirmation."""


class ProposalAdmissionConflict(ProposalError):
    """A prepared invocation conflicts with its request or durable records."""


class ProposalAdmissionNeedsReconciliation(ProposalError):
    """Admission cannot replay a proposal whose lifecycle has progressed."""


@dataclass(frozen=True)
class ProposalInvocation:
    """Server-owned tool identity, separate from operation preconditions."""

    invocation_id: str
    provider_step: int
    tool_call_id: str

    def __post_init__(self) -> None:
        if (type(self.invocation_id) is not str or not self.invocation_id.strip()
                or len(self.invocation_id) > 512 or type(self.provider_step) is not int
                or self.provider_step < 1 or type(self.tool_call_id) is not str):
            raise ProposalAdmissionConflict("invalid proposal invocation identity")

    def to_dict(self) -> dict[str, Any]:
        return {"invocation_id": self.invocation_id, "provider_step": self.provider_step,
                "tool_call_id": self.tool_call_id}


def _check_prepared_type(value):
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ProposalAdmissionConflict("prepared proposal requires string JSON keys")
            _check_prepared_type(item)
    elif type(value) is list:
        for item in value:
            _check_prepared_type(item)
    elif value is not None and type(value) not in {str, int, float, bool}:
        raise ProposalAdmissionConflict("prepared proposal requires JSON values")


def _canonical_prepared(value: Any) -> str:
    """Keep JSON types exact and serialize each document once for replay."""
    try:
        _check_prepared_type(value)
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (ValueError, TypeError, RecursionError) as exc:
        raise ProposalAdmissionConflict("invalid prepared proposal JSON") from exc


def _prepared_digest(value: Any) -> str:
    return hashlib.sha256(_canonical_prepared(value).encode("utf-8")).hexdigest()


def _unique_prepared_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ProposalAdmissionConflict("duplicate prepared proposal field")
        value[key] = item
    return value


def _admission(path: Path):
    try:
        first, state = journal_latest(path, "admission")
    except ValueError as exc:
        raise ProposalAdmissionConflict("corrupt prepared proposal record") from exc
    if first is None:
        raise ProposalAdmissionConflict("incomplete prepared proposal record")
    return first, state


def _read_complete_records(path: Path) -> list[dict[str, Any]]:
    """The live host and recorded provider both require one complete prepared admission."""
    row, review = _admission(path)
    if review:
        raise ProposalAdmissionConflict("prepared proposal must contain one record")
    return [row]


def _owned_row(row, proposal_id):
    if row.get("proposal_id") != proposal_id:
        raise ValueError("Check the proposal identity against the stored journal before continuing")
    return row


def _proposal_identity(value):
    return dict(
        proposal_id=str(value["proposal_id"]),
        operation_id=str(value["operation_id"]),
        operation_version=str(value["operation_version"]),
        revision=int(value["revision"]),
        fingerprint=str(value["fingerprint"]),
        session_id=str(value["session_id"]),
        chain_id=str(value["chain_id"]),
        command_id=value.get("command_id"),
        target=dict(value.get("target") or {}),
        preconditions=dict(value.get("preconditions") or {}),
    )


def _source_changed(preconditions, context, head):
    expected_context = preconditions.get("context_fingerprint")
    expected_head = preconditions.get("active_head_run_id")
    return ((expected_context is not None and context != expected_context)
            or (expected_head is not None and head != expected_head))


@dataclass(frozen=True)
class ProposalRevision:
    proposal_id: str
    operation_id: str
    operation_version: str
    revision: int
    session_id: str
    chain_id: str
    command_id: str | None
    target: dict[str, Any]
    preconditions: dict[str, Any]
    changes: dict[str, Any]
    evidence_refs: tuple[str, ...]
    expected_effect: tuple[str, ...]
    risks: tuple[str, ...]
    created_at: str
    fingerprint: str
    status: str = "pending"

    def matches_fit(self, identity):
        from ..research_contracts import same_request
        return same_request(fit_identity(self.to_dict()), identity)

    def has_valid_fingerprint(self) -> bool:
        row = self.to_dict()
        identity = {key: row[key] for key in ("proposal_id", "operation_id", "operation_version", "revision",
                    "target", "preconditions", "changes", "evidence_refs", "expected_effect", "risks")}
        canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True)
        return self.fingerprint == hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {"record_type": "revision", **vars(self), "evidence_refs": list(self.evidence_refs),
                "expected_effect": list(self.expected_effect), "risks": list(self.risks)}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ProposalRevision":
        return cls(
            **_proposal_identity(value),
            changes=dict(value.get("changes") or {}),
            evidence_refs=tuple(str(item) for item in value.get("evidence_refs", [])),
            expected_effect=tuple(str(item) for item in value.get("expected_effect", [])),
            risks=tuple(str(item) for item in value.get("risks", [])),
            created_at=str(value["created_at"]),
            status=str(value.get("status", "pending")),
        )


@dataclass(frozen=True)
class _ProposalReview:
    proposal_id: str
    operation_id: str
    operation_version: str
    revision: int
    fingerprint: str
    session_id: str
    chain_id: str
    command_id: str | None
    target: dict[str, Any]
    preconditions: dict[str, Any]
    actor_type: str


@dataclass(frozen=True)
class ProposalConfirmation(_ProposalReview):
    confirmed_at: str
    status: str
    changes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"record_type": "confirmation", **vars(self)}

    def matches_revision(self, revision: ProposalRevision) -> bool:
        from ..research_contracts import same_request

        return (self.status == "confirmed" and revision.has_valid_fingerprint()
                and same_request(_proposal_identity(vars(self)), _proposal_identity(vars(revision)))
                and same_request(self.changes, revision.changes))

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ProposalConfirmation":
        return cls(
            **_proposal_identity(value),
            actor_type=str(value["actor_type"]),
            confirmed_at=str(value["confirmed_at"]),
            status=str(value["status"]),
            changes=dict(value.get("changes") or {}),
        )


@dataclass(frozen=True)
class ProposalDecision(_ProposalReview):
    """An append-only user disposition for a proposal before execution."""

    decided_at: str
    status: str
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"record_type": "decision", **vars(self)}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ProposalDecision":
        return cls(
            **_proposal_identity(value),
            actor_type=str(value["actor_type"]),
            decided_at=str(value["decided_at"]),
            status=str(value["status"]),
            reason=value.get("reason"),
        )


def is_single_fit(operation_id, changes, preconditions):
    if operation_id == "model.genesis":
        return isinstance(preconditions.get("genesis_draft"), dict)
    steps = changes.get("steps")
    return (operation_id == "operation.multi_step" and isinstance(steps, list)
            and len(steps) == 1 and isinstance(steps[0], dict)
            and steps[0].get("operation_id") == "model.genesis"
            and bool(preconditions.get("source_artifact_fingerprint")))


INDEXED_PREFIXES = ("proposal_fit_", "proposal_table_")


def table_request(operation_id, changes, preconditions):
    """Only a closed transformation graph over one pinned input is replayable by shape."""
    if (operation_id != "operation.multi_step" or not preconditions.get("source_artifact_fingerprint")
            or set(changes) != {"steps"} or not isinstance(changes["steps"], list) or not changes["steps"]):
        return False
    from ..data_operation_registry import get_data_operation

    labels = set()
    for step in changes["steps"]:
        if not isinstance(step, dict) or not isinstance(step.get("spec"), dict):
            return False
        operation, label = step.get("operation_id"), step.get("step_id")
        if not isinstance(operation, str) or not isinstance(label, str) or not label or label in labels:
            return False
        definition = get_data_operation(operation) if operation.startswith("data.") else None
        if not definition or definition.secondary_input or operation != definition.workflow_operation_id:
            return False
        dependencies = step.get("depends_on", [])
        if not isinstance(dependencies, list) or not all(isinstance(s, str) and s in labels for s in dependencies):
            return False
        for holder in (step, step["spec"]):
            if "source" in holder:
                ref = holder["source"]
                if not isinstance(ref, dict) or not isinstance(ref.get("from_step"), str) or ref["from_step"] not in labels:
                    return False
        labels.add(label)
    return True


def _table_identity(identity):
    steps = identity["changes"]["steps"]
    labels = {step["step_id"]: i for i, step in enumerate(steps)}
    def local(label):
        return labels.get(label, label)

    def normalized(step):
        row = {**step, "step_id": local(step["step_id"]),
               "depends_on": [local(s) for s in step.get("depends_on", [])],
               "expected_artifacts": step.get("expected_artifacts", [])}
        def relabel_source(holder):
            if "source" not in holder:
                return holder
            source = holder["source"]
            return {**holder, "source": {**source, "from_step": local(source["from_step"])}}

        return relabel_source({**row, "spec": relabel_source(row["spec"])})

    pins = dict(identity["preconditions"])
    if isinstance(pins.get("data_input_bindings"), dict):
        pins["data_input_bindings"] = [[local(k), v] for k, v in sorted(pins["data_input_bindings"].items(),
                                         key=lambda item: labels.get(item[0], len(labels)))]
    return {**identity, "preconditions": pins, "changes": {"steps": [normalized(s) for s in steps]}}


def fit_identity(request):
    identity = {key: request[key] for key in (
        "session_id", "chain_id", "operation_id", "operation_version", "target", "preconditions",
        "changes", "evidence_refs", "risks")}
    if table_request(request["operation_id"], request["changes"], request["preconditions"]):
        return _table_identity({**identity, "expected_effect": request["expected_effect"]})
    return identity


class ProposalStore:
    """Project-local append-only proposal and confirmation store."""

    def __init__(self, root: Path | str, *, create: bool = True) -> None:
        self.root = Path(root)
        self.proposals_dir = self.root / "proposals"
        if create:
            self.proposals_dir.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()

    @contextmanager
    def _creation_lock(self):
        with self._lock, exclusive_jsonl_lock(self.proposals_dir / "creation"):
            yield

    def _fit_slot(self, request, scope):
        """Find a stable review identity while the ordinary creation lock is held."""
        if request.get("plan_only") or request.get("proposal_id"):
            return None, None
        parts = request["operation_id"], request["changes"], request["preconditions"]
        if is_single_fit(*parts):
            prefix = "proposal_fit_"
        elif scope and table_request(*parts):
            prefix = "proposal_table_"
        else:
            return None, None
        identity = fit_identity(request)
        key = _prepared_digest([identity, scope])
        while True:
            proposal_id = prefix + key
            if not self._path(proposal_id).exists():
                return proposal_id, None
            prior, status = self.latest_revision_status(proposal_id)
            if (prior.revision == 1 and prior.has_valid_fingerprint()
                    and status in {"pending", "confirmed"}
                    and prior.matches_fit(identity)):
                return proposal_id, prior
            key = _prepared_digest([key, prior.fingerprint, prior.revision])

    def create(
        self,
        *,
        session_id: str,
        chain_id: str,
        operation_id: str,
        target: dict[str, Any],
        preconditions: dict[str, Any],
        changes: dict[str, Any],
        evidence_refs: Iterable[str],
        expected_effect: Iterable[str],
        risks: Iterable[str],
        operation_version: str = "v1",
        command_id: str | None = None,
        proposal_id: str | None = None,
        plan_only: bool = False,
        fit_scope: str | None = None,
    ) -> ProposalRevision:
        evidence_refs, expected_effect, risks = tuple(evidence_refs), tuple(expected_effect), tuple(risks)
        request = dict(session_id=session_id, chain_id=chain_id, operation_id=operation_id,
                       operation_version=operation_version, command_id=command_id, target=target,
                       preconditions=preconditions, changes=changes, evidence_refs=list(evidence_refs),
                       expected_effect=list(expected_effect), risks=list(risks))
        with self._creation_lock():
            slot, prior = self._fit_slot({**request, "proposal_id": proposal_id, "plan_only": plan_only}, fit_scope)
            if prior is not None:
                return prior
            proposal_id = proposal_id or slot or identity_value(
                owner="agent.proposal.create", slot="proposal_id", inputs=request,
                create=lambda: f"proposal_{uuid4().hex}")
            path = self._path(proposal_id)
            if path.exists():
                raise ProposalConfirmationError(f"proposal already exists: {proposal_id}")
            proposal = self._build_revision(
                proposal_id=proposal_id,
                operation_id=operation_id,
                operation_version=operation_version,
                revision=1,
                session_id=session_id,
                chain_id=chain_id,
                command_id=command_id,
                target=target,
                preconditions=preconditions,
                changes=changes,
                evidence_refs=evidence_refs,
                expected_effect=expected_effect,
                risks=risks,
                plan_only=plan_only,
            )
            append_jsonl_atomic(path, proposal.to_dict())
            return proposal

    def create_prepared(
        self,
        *,
        invocation: ProposalInvocation,
        session_id: str,
        chain_id: str,
        operation_id: str,
        target: dict[str, Any],
        preconditions: dict[str, Any],
        changes: dict[str, Any],
        evidence_refs: Iterable[str],
        expected_effect: Iterable[str],
        risks: Iterable[str],
        operation_version: str = "v1",
        command_id: str | None = None,
        proposal_id: str | None = None,
        plan_only: bool = False,
        fit_scope: str | None = None,
    ) -> ProposalRevision:
        """Commit one prepared first revision, or verify its pending replay.

        This lock serializes proposal records only. It is not a fencing token
        for the session, turn store, notifications or concurrent approval.
        """
        request = {
            "session_id": session_id, "chain_id": chain_id, "command_id": command_id,
            "proposal_id": proposal_id, "operation_id": operation_id,
            "operation_version": operation_version, "target": target,
            "preconditions": preconditions, "changes": changes,
            "evidence_refs": list(evidence_refs), "expected_effect": list(expected_effect),
            "risks": list(risks),
            **({"plan_only": True} if plan_only else {}),
            **({"fit_scope": fit_scope} if fit_scope is not None else {}),
        }
        request = json.loads(_canonical_prepared(request))
        key = hashlib.sha256(invocation.invocation_id.encode("utf-8")).hexdigest()
        prepared_path = self.proposals_dir / "prepared" / f"{key}.jsonl"
        with self._creation_lock():
            if prepared_path.exists():
                [row] = _read_complete_records(prepared_path)
                if ("fit_scope" in request and "fit_scope" not in (row.get("request") or {})
                        and not str((row.get("revision") or {}).get("proposal_id", "")).startswith(INDEXED_PREFIXES)
                        and (is_single_fit(operation_id, changes, preconditions)
                             or table_request(operation_id, changes, preconditions))):
                    request.pop("fit_scope")
                if (set(row) != {"schema_version", "invocation", "request", "request_sha256",
                                 "revision", "revision_sha256"}
                        or row["schema_version"] != "agent.prepared_proposal.v1"
                        or _canonical_prepared(row["invocation"]) != _canonical_prepared(invocation.to_dict())
                        or type(row["request"]) is not dict
                        or row["request_sha256"] != _prepared_digest(
                            {"invocation": row["invocation"], "request": row["request"]})
                        or _canonical_prepared(row["request"]) != _canonical_prepared(request)
                        or row["revision_sha256"] != _prepared_digest(row["revision"])):
                    raise ProposalAdmissionConflict("prepared proposal request or scope conflict")
                proposal = self._verified_prepared_revision(row["revision"], request)
            else:
                slot, prior = self._fit_slot(request, fit_scope)
                revision_request = {**request, "proposal_id": slot or proposal_id or identity_value(
                    owner="agent.proposal.prepare", slot="proposal_id",
                    inputs={"invocation": invocation.to_dict(), "request": request},
                    create=lambda: f"proposal_{uuid4().hex}")}
                self._path(revision_request["proposal_id"])
                revision_request.pop("fit_scope", None)
                proposal = prior or self._build_revision(**revision_request, revision=1)
                row = {"schema_version": "agent.prepared_proposal.v1", "invocation": invocation.to_dict(),
                       "request": request, "request_sha256": _prepared_digest(
                           {"invocation": invocation.to_dict(), "request": request}),
                       "revision": proposal.to_dict(), "revision_sha256": _prepared_digest(proposal.to_dict())}
                append_jsonl_atomic(prepared_path, row)
            path = self._path(proposal.proposal_id)
            if path.exists():
                committed, review = _admission(path)
                if _canonical_prepared(committed) != _canonical_prepared(proposal.to_dict()):
                    if not proposal.proposal_id.startswith(INDEXED_PREFIXES):
                        raise ProposalAdmissionConflict("prepared proposal first revision conflict")
                    proposal = self._verified_prepared_revision(committed, request)
                    if committed["proposal_id"] != path.stem:
                        raise ProposalAdmissionConflict("prepared proposal first revision conflict")
                if review:
                    if not proposal.proposal_id.startswith(INDEXED_PREFIXES) or self.latest_revision_status(
                            proposal.proposal_id) != (proposal, "confirmed"):
                        raise ProposalAdmissionNeedsReconciliation("proposal admission needs_reconciliation")
            else:
                append_jsonl_atomic(path, proposal.to_dict())
            return proposal

    @staticmethod
    def _verified_prepared_revision(value: Any, request: dict[str, Any]) -> ProposalRevision:
        try:
            proposal = ProposalRevision.from_dict(value)
            status = "plan_prepared" if request.get("plan_only") else "pending"
            if (_canonical_prepared(proposal.to_dict()) != _canonical_prepared(value)
                    or proposal.revision != 1 or proposal.status != status
                    or (request["proposal_id"] is not None and proposal.proposal_id != request["proposal_id"])):
                raise ValueError("invalid prepared revision shape")
            datetime.fromisoformat(proposal.created_at)
            indexed_fit = proposal.proposal_id.startswith("proposal_fit_") and is_single_fit(
                proposal.operation_id, proposal.changes, proposal.preconditions)
            indexed_table = bool(request.get("fit_scope") and not request.get("plan_only")
                                 and proposal.proposal_id.startswith("proposal_table_")
                                 and table_request(proposal.operation_id, proposal.changes, proposal.preconditions)
                                 and proposal.matches_fit(fit_identity(request)))
            for name in ("session_id", "chain_id", "command_id", "operation_id", "operation_version",
                         "target", "preconditions", "changes"):
                if indexed_table and name in ("changes", "command_id", "preconditions"):
                    continue
                if name == "command_id" and indexed_fit:
                    continue
                if _canonical_prepared(value[name]) != _canonical_prepared(request[name]):
                    raise ValueError("invalid prepared revision scope")
            for name in ("evidence_refs", "expected_effect", "risks"):
                if name == "expected_effect" and indexed_fit:
                    continue
                if value[name] != [str(item) for item in request[name]]:
                    raise ValueError("invalid prepared revision sequence")
            if not proposal.has_valid_fingerprint():
                raise ValueError("invalid prepared revision fingerprint")
            return proposal
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ProposalAdmissionConflict("corrupt prepared proposal revision") from exc

    def activate_plan_proposal(self, proposal: ProposalRevision) -> ProposalRevision:
        """Publish a previously prepared proposal without changing its confirmation identity."""
        with self._creation_lock():
            latest, status = self.latest_revision_status(proposal.proposal_id)
            if latest != proposal:
                raise ProposalConfirmationError("the plan proposal revision changed")
            if status == "plan_prepared":
                append_jsonl_atomic(self._path(proposal.proposal_id), {"record_type": "plan_activation",
                    "revision": proposal.revision, "fingerprint": proposal.fingerprint, "status": "pending"})
            elif status != "pending":
                raise ProposalConfirmationError(f"proposal is {status}")
            return replace(latest, status="pending")

    def revise(
        self,
        proposal_id: str,
        *,
        base_revision: int,
        changes: dict[str, Any],
        expected_effect: Iterable[str] | None = None,
        risks: Iterable[str] | None = None,
    ) -> ProposalRevision:
        with self._creation_lock():
            latest, status = self.latest_revision_status(proposal_id)
            if latest.revision != base_revision:
                raise ProposalConfirmationError("proposal revision is not current")
            if status != "pending":
                raise ProposalConfirmationError("proposal is no longer editable")
            preconditions = latest.preconditions
            if latest.operation_id == "operation.multi_step":
                from ..services.research_history import bind_data_inputs

                preconditions = bind_data_inputs(self.root.parent, latest.target, changes["steps"],
                                                       {k: v for k, v in preconditions.items() if k != "data_input_bindings"})
            revised = self._build_revision(
                proposal_id=latest.proposal_id,
                operation_id=latest.operation_id,
                operation_version=latest.operation_version,
                revision=latest.revision + 1,
                session_id=latest.session_id,
                chain_id=latest.chain_id,
                command_id=latest.command_id,
                target=latest.target,
                preconditions=preconditions,
                changes=changes,
                evidence_refs=latest.evidence_refs,
                expected_effect=latest.expected_effect if expected_effect is None else expected_effect,
                risks=risks or latest.risks,
                _identity_previous=latest.to_dict(),
            )
            append_jsonl_atomic(self._path(proposal_id), revised.to_dict())
            return revised

    def confirm(
        self,
        proposal_id: str,
        *,
        revision: int,
        fingerprint: str,
        actor_type: str,
        current_context_fingerprint: str | None,
        current_active_head_run_id: str | None,
        reviewed: ProposalRevision | None = None,
    ) -> ProposalConfirmation:
        with self._creation_lock():
            latest, status = self.latest_revision_status(proposal_id)
            if revision != latest.revision:
                raise ProposalConfirmationError("proposal revision is not current")
            if fingerprint != latest.fingerprint or latest.proposal_id != proposal_id or not latest.has_valid_fingerprint():
                raise ProposalConfirmationError("proposal fingerprint mismatch")
            if reviewed is not None and reviewed != latest:
                raise ProposalConfirmationError("proposal identity changed after review")
            if status == "confirmed":
                existing = self.latest_confirmation(proposal_id)
                if existing is not None and existing.matches_revision(latest):
                    return existing
            if status != "pending":
                raise ProposalConfirmationError(f"proposal is {status}")

            stale = _source_changed(latest.preconditions, current_context_fingerprint, current_active_head_run_id)
            reason = "proposal preconditions changed"
            if not stale and latest.operation_id == "operation.multi_step":
                from ..services.research_history import PlanBindingError, verify_data_input_bindings

                try:
                    verify_data_input_bindings(self.root.parent, latest.target, latest.changes["steps"], latest.preconditions)
                except PlanBindingError as exc:
                    stale = True
                    reason = str(exc)
                except (KeyError, OSError, TypeError, ValueError):
                    stale = True
            identity_inputs = {"previous": latest.to_dict(), "revision": revision, "fingerprint": fingerprint,
                               "actor_type": actor_type, "current_context_fingerprint": current_context_fingerprint,
                               "current_active_head_run_id": current_active_head_run_id}
            confirmation = ProposalConfirmation(
                **_proposal_identity(vars(latest)), actor_type=actor_type,
                confirmed_at=identity_value(
                    owner="agent.proposal.confirm_stale" if stale else "agent.proposal.confirm",
                    slot="confirmed_at", inputs=identity_inputs, create=_now),
                status="stale" if stale else "confirmed", changes=latest.changes,
            )
            append_jsonl_atomic(self._path(proposal_id), confirmation.to_dict())
            if stale:
                raise ProposalStaleError(reason)
            return confirmation

    def decline(
        self,
        proposal_id: str,
        *,
        actor_type: str,
        reason: str | None = None,
    ) -> ProposalDecision:
        return self.decline_with_status(proposal_id, actor_type=actor_type, reason=reason)[0]

    def decline_with_status(
        self, proposal_id: str, *, actor_type: str, reason: str | None = None,
        expected: tuple[int, str] | None = None,
    ) -> tuple[ProposalDecision, bool, bool]:
        with self._creation_lock():
            latest, status = self.latest_revision_status(proposal_id)
            if expected is not None and expected != (latest.revision, latest.fingerprint):
                raise ProposalConfirmationError("proposal revision or fingerprint changed")
            if status == "declined":
                existing = self.latest_decision(proposal_id)
                if existing is not None:
                    return existing, False, False
            refusing_preparation = status == "plan_prepared" and expected is not None and actor_type == "system"
            if status != "pending" and not refusing_preparation:
                raise ProposalConfirmationError(f"proposal is {status}")
            decision = ProposalDecision(
                **_proposal_identity(vars(latest)), actor_type=actor_type,
                decided_at=identity_value(owner="agent.proposal.decline", slot="decided_at",
                                          inputs={"previous": latest.to_dict(), "actor_type": actor_type,
                                                  "reason": reason}, create=_now),
                status="declined",
                reason=reason,
            )
            append_jsonl_atomic(self._path(proposal_id), decision.to_dict())
            last_pending = not refusing_preparation and expected is not None and not any(
                status == "pending" for _, status in self._session_snapshots(decision.session_id)
            )
            return decision, True, last_pending

    def latest_revision(self, proposal_id: str) -> ProposalRevision:
        return self.latest_revision_status(proposal_id)[0]

    def latest_revision_status(self, proposal_id: str) -> tuple[ProposalRevision, str]:
        """Read one immutable journal generation for both the revision and its review status."""
        row, status = journal_latest(self._path(proposal_id), "revision")
        if row is None:
            raise KeyError(f"unknown proposal: {proposal_id}")
        revision = ProposalRevision.from_dict(_owned_row(row, proposal_id))
        return revision, revision.status if status is None else status

    def latest_revisions_for_session(self, session_id: str) -> list[ProposalRevision]:
        """Return the latest immutable revision for proposals owned by a session."""

        with self._lock:
            return sorted((row for row, _ in self._session_snapshots(session_id)),
                          key=lambda item: (item.created_at, item.proposal_id))

    def _session_snapshots(self, session_id):
        if not session_id or Path(session_id).name != session_id:
            raise ValueError("session_id must be a non-empty path-safe identifier")
        for path in self.proposals_dir.glob("*.jsonl"):
            try:
                revision, status = self.latest_revision_status(path.stem)
            except (KeyError, ValueError):
                continue
            if revision.session_id == session_id:
                yield revision, status

    def revisions(self, proposal_id: str) -> list[ProposalRevision]:
        return [
            ProposalRevision.from_dict(_owned_row(item, proposal_id))
            for item in iter_jsonl(self._path(proposal_id))
            if item.get("record_type") == "revision"
        ]

    def latest_confirmation(self, proposal_id: str) -> ProposalConfirmation | None:
        return self._latest_event(proposal_id, "confirmation", ProposalConfirmation)

    def latest_decision(self, proposal_id: str) -> ProposalDecision | None:
        return self._latest_event(proposal_id, "decision", ProposalDecision)

    def _latest_event(self, proposal_id, kind, model):
        item, _ = journal_latest(self._path(proposal_id), kind)
        return model.from_dict(_owned_row(item, proposal_id)) if item is not None else None

    def validate_confirmation_preconditions(
        self,
        proposal_id: str,
        *,
        current_context_fingerprint: str | None,
        current_active_head_run_id: str | None,
    ) -> ProposalConfirmation:
        return self.confirmed_review(proposal_id, current_context_fingerprint=current_context_fingerprint,
                                     current_active_head_run_id=current_active_head_run_id)[1]

    def confirmed_review(
        self, proposal_id: str, *, current_context_fingerprint: str | None,
        current_active_head_run_id: str | None,
    ) -> tuple[ProposalRevision, ProposalConfirmation]:
        """Validate the reviewed revision and its decision in one journal generation."""
        row, review = journal_latest(self._path(proposal_id), "review")
        if row is None:
            raise ProposalConfirmationError("proposal is not confirmed")
        if (review is None or any(item.get("proposal_id") != proposal_id or
                                  type(item.get("revision")) is not int for item in (row, review))):
            raise ProposalStaleError("the confirmed revision is no longer current")
        revision, confirmation = ProposalRevision.from_dict(row), ProposalConfirmation.from_dict(review)
        if not confirmation.matches_revision(revision):
            raise ProposalStaleError("the confirmation does not match the reviewed proposal")
        if _source_changed(confirmation.preconditions, current_context_fingerprint, current_active_head_run_id):
            raise ProposalStaleError("proposal preconditions changed")
        return revision, confirmation

    def latest_status(self, proposal_id: str) -> str:
        return self.latest_revision_status(proposal_id)[1]

    def _path(self, proposal_id: str) -> Path:
        if not proposal_id or Path(proposal_id).name != proposal_id:
            raise ValueError("proposal_id must be path-safe")
        return self.proposals_dir / f"{proposal_id}.jsonl"

    @staticmethod
    def _build_revision(
        *,
        proposal_id: str,
        operation_id: str,
        operation_version: str,
        revision: int,
        session_id: str,
        chain_id: str,
        command_id: str | None,
        target: dict[str, Any],
        preconditions: dict[str, Any],
        changes: dict[str, Any],
        evidence_refs: Iterable[str],
        expected_effect: Iterable[str],
        risks: Iterable[str],
        _identity_previous: dict[str, Any] | None = None,
        plan_only: bool = False,
    ) -> ProposalRevision:
        evidence = tuple(str(item) for item in evidence_refs)
        effects = tuple(str(item) for item in expected_effect)
        risk_items = tuple(str(item) for item in risks)
        identity = {
            "proposal_id": proposal_id,
            "operation_id": operation_id,
            "operation_version": operation_version,
            "revision": revision,
            "target": dict(target),
            "preconditions": dict(preconditions),
            "changes": dict(changes),
            "evidence_refs": evidence,
            "expected_effect": effects,
            "risks": risk_items,
        }
        canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True, default=list)
        fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return ProposalRevision(
            **identity, session_id=session_id, chain_id=chain_id, command_id=command_id,
            created_at=identity_value(owner="agent.proposal.revision", slot="created_at",
                                      inputs={"revision": {**json.loads(canonical), "session_id": session_id,
                                                           "chain_id": chain_id, "command_id": command_id},
                                              "previous": _identity_previous}, create=_now),
            fingerprint=fingerprint,
            status="plan_prepared" if plan_only else "pending",
        )


def operation_ids(proposal: ProposalRevision) -> list[str]:
    if proposal.operation_id == "operation.multi_step":
        return [str(step.get("operation_id", "")) for step in proposal.changes.get("steps") or ()
                if isinstance(step, dict)]
    return [proposal.operation_id]
