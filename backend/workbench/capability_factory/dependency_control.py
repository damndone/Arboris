"""Durable proposal binding for high-risk dependency acquisition."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .contracts import _digest, _sequence, _text
from .dependency_contract import DependencyLock
from ..custom_capability.canonical import domain_digest
from ..repository.proposals import (
    HUMAN_REVIEWERS,
    ProposalConfirmation,
    ProposalError,
    ProposalRevision,
    ProposalStore,
)
from ..repository.risk import RiskAuthorization, RiskAuthorizationError, RiskAuthorizationStore


DEPENDENCY_ACQUISITION_OPERATION = "capability.dependency.acquire"
DEPENDENCY_OPERATION_VERSION = "v1"


class DependencyControlError(ValueError):
    """Raised when dependency acquisition skips a required control boundary."""


@dataclass(frozen=True, slots=True)
class DependencyAcquisitionProposal:
    proposal_id: str
    lock_ref: str
    policy_ref: str
    index_snapshot_ref: str
    artifact_refs: tuple[str, ...]
    status: str = "pending_confirmation"
    confirmation_ref: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "proposal_id", _text(self.proposal_id, "proposal_id"))
        object.__setattr__(self, "lock_ref", _digest(self.lock_ref, "lock_ref"))
        object.__setattr__(self, "policy_ref", _digest(self.policy_ref, "policy_ref"))
        object.__setattr__(
            self,
            "index_snapshot_ref",
            _digest(self.index_snapshot_ref, "index_snapshot_ref"),
        )
        refs = _sequence(self.artifact_refs, "artifact_refs")
        if any(len(item) != 64 for item in refs):
            raise DependencyControlError("artifact_refs must contain SHA-256 digests")
        object.__setattr__(self, "artifact_refs", tuple(_digest(item, "artifact_ref") for item in refs))
        if self.status not in {"pending_confirmation", "confirmed"}:
            raise DependencyControlError("unsupported dependency proposal status")
        if self.status == "confirmed":
            if self.confirmation_ref is None:
                raise DependencyControlError("confirmed proposal needs confirmation_ref")
            object.__setattr__(self, "confirmation_ref", _digest(self.confirmation_ref, "confirmation_ref"))
        elif self.confirmation_ref is not None:
            raise DependencyControlError("pending proposal cannot have confirmation_ref")

    @property
    def operation_id(self) -> str:
        return DEPENDENCY_ACQUISITION_OPERATION

    @property
    def operation_version(self) -> str:
        return DEPENDENCY_OPERATION_VERSION

    @property
    def risk_level(self) -> str:
        return "high"

    @property
    def confirmation_policy(self) -> str:
        return "required"

    @property
    def risk_authorization_policy(self) -> str:
        return "explicit_single_use"

    @property
    def user_data_access(self) -> bool:
        return False

    @property
    def execution_allowed(self) -> bool:
        """CF2 creates a binding only; no fetched code can execute here."""

        return False

    @property
    def content_digest(self) -> str:
        return domain_digest(
            "workbench.capability_factory.dependency_acquisition_proposal/v1",
            {
                "proposal_id": self.proposal_id,
                "operation_id": self.operation_id,
                "operation_version": self.operation_version,
                "lock_ref": self.lock_ref,
                "policy_ref": self.policy_ref,
                "index_snapshot_ref": self.index_snapshot_ref,
                "artifact_refs": list(self.artifact_refs),
            },
        )

    def review_target(self):
        return {"dependency_proposal_digest": self.content_digest, "lock_ref": self.lock_ref,
                "index_snapshot_ref": self.index_snapshot_ref}

    def review_changes(self):
        return {"artifact_refs": list(self.artifact_refs), "policy_ref": self.policy_ref}

    def matches_review(self, review: ProposalConfirmation | ProposalRevision):
        return (review.operation_id == self.operation_id and review.operation_version == self.operation_version
                and review.target == self.review_target() and review.changes == self.review_changes()
                and review.preconditions.get("context_fingerprint") == self.content_digest
                and bool(review.preconditions.get("active_head_run_id")))

    def risk_binding(self) -> dict[str, Any]:
        if self.status != "confirmed":
            raise DependencyControlError("dependency acquisition requires user confirmation")
        return {
            "operation_id": self.operation_id,
            "operation_version": self.operation_version,
            "proposal_id": self.proposal_id,
            "proposal_digest": self.content_digest,
            "lock_ref": self.lock_ref,
            "index_snapshot_ref": self.index_snapshot_ref,
            "risk_level": self.risk_level,
            "risk_authorization_policy": self.risk_authorization_policy,
        }


@dataclass(frozen=True, slots=True)
class DependencyAuthorizationReceipt:
    """The durable proposal/risk boundary; it intentionally has no executor."""

    proposal: DependencyAcquisitionProposal
    proposal_revision: ProposalRevision
    confirmation: ProposalConfirmation
    risk_authorization: RiskAuthorization

    @property
    def execution_allowed(self) -> bool:
        return False

    def consume_for_fetch(self, *, root: Path | str, lock: DependencyLock, snapshot_ref: str) -> None:
        """Reconstruct the declared acquisition and consume only a matching durable human review."""
        proposal, grant = self.proposal, self.risk_authorization
        if not isinstance(proposal, DependencyAcquisitionProposal) or not isinstance(grant, RiskAuthorization):
            raise DependencyControlError("dependency fetch requires a typed proposal and grant")
        expected = DependencyAcquisitionControl().create_proposal(
            lock=lock, index_snapshot_ref=snapshot_ref, proposal_id=proposal.proposal_id,
        )
        if (proposal.status != "confirmed" or proposal.execution_allowed or not grant.token
                or proposal != replace(expected, status="confirmed", confirmation_ref=grant.fingerprint)):
            raise DependencyControlError("dependency proposal is not confirmed for this lock and grant")
        try:
            revision, review = ProposalStore(root, create=False).confirmed_review(
                proposal.proposal_id, current_context_fingerprint=expected.content_digest,
                current_active_head_run_id=grant.active_head_run_id,
            )
        except (KeyError, TypeError, OSError, ProposalError, ValueError) as error:
            raise DependencyControlError("dependency proposal confirmation is unavailable") from error
        if (revision != self.proposal_revision or review != self.confirmation
                or not expected.matches_review(review)
                or review.actor_type not in HUMAN_REVIEWERS or review.actor_type != grant.actor_type):
            raise DependencyControlError("dependency receipt differs from the durable review")
        binding = _grant_binding(review)
        if any(getattr(grant, key) != value for key, value in binding.items()):
            raise DependencyControlError("dependency grant binding differs from the durable review")
        execution_key = domain_digest(
            "workbench.capability_factory.dependency_fetch_authorization/v1",
            {"proposal_id": expected.proposal_id, "lock_ref": expected.lock_ref,
             "index_snapshot_ref": expected.index_snapshot_ref, "artifact_refs": list(expected.artifact_refs)},
        )
        try:
            RiskAuthorizationStore(root, create=False).consume(
                grant.authorization_id, token=grant.token, execution_key=execution_key,
                actor_type=review.actor_type, **binding,
            )
        except (KeyError, OSError, RiskAuthorizationError, ValueError) as error:
            raise DependencyControlError("dependency risk grant failed durable binding checks") from error


def _require_context(value: str, field: str) -> str:
    try:
        return _text(value, field)
    except ValueError as error:
        raise DependencyControlError(str(error)) from error


def _grant_binding(review: ProposalConfirmation) -> dict[str, Any]:
    return {
        "operation_id": review.operation_id,
        "operation_version": review.operation_version,
        "proposal_id": review.proposal_id,
        "revision": review.revision,
        "fingerprint": review.fingerprint,
        "session_id": review.session_id,
        "chain_id": review.chain_id,
        "active_head_run_id": review.preconditions["active_head_run_id"],
    }


class DependencyAcquisitionControl:
    """Produce a high-risk proposal without registering an executable tool."""

    def create_proposal(
        self,
        *,
        lock: DependencyLock,
        index_snapshot_ref: str,
        proposal_id: str,
    ) -> DependencyAcquisitionProposal:
        if not isinstance(lock, DependencyLock):
            raise DependencyControlError("lock must be a DependencyLock")
        return DependencyAcquisitionProposal(
            proposal_id=proposal_id,
            lock_ref=lock.content_digest,
            policy_ref=lock.resolver_policy_digest,
            index_snapshot_ref=index_snapshot_ref,
            artifact_refs=tuple(item.artifact_digest for item in lock.requirements),
        )

    def confirm(
        self,
        proposal: DependencyAcquisitionProposal,
        *,
        confirmation_ref: str,
    ) -> DependencyAcquisitionProposal:
        if not isinstance(proposal, DependencyAcquisitionProposal):
            raise DependencyControlError("proposal must be a DependencyAcquisitionProposal")
        if proposal.status != "pending_confirmation":
            raise DependencyControlError("dependency proposal is not pending confirmation")
        try:
            confirmation_ref = _digest(confirmation_ref, "confirmation_ref")
        except ValueError as error:
            raise DependencyControlError(str(error)) from error
        return replace(proposal, status="confirmed", confirmation_ref=confirmation_ref)

    def persist_proposal(
        self,
        proposal: DependencyAcquisitionProposal,
        *,
        root: Path | str,
        session_id: str,
        chain_id: str,
        active_head_run_id: str,
        command_id: str | None = None,
    ) -> ProposalRevision:
        """Persist one dependency proposal in the existing append-only store."""

        if not isinstance(proposal, DependencyAcquisitionProposal):
            raise DependencyControlError("proposal must be a DependencyAcquisitionProposal")
        session_id = _require_context(session_id, "session_id")
        chain_id = _require_context(chain_id, "chain_id")
        active_head_run_id = _require_context(active_head_run_id, "active_head_run_id")
        return ProposalStore(root).create(
            session_id=session_id,
            chain_id=chain_id,
            operation_id=proposal.operation_id,
            operation_version=proposal.operation_version,
            target=proposal.review_target(),
            preconditions={
                "context_fingerprint": proposal.content_digest,
                "active_head_run_id": active_head_run_id,
            },
            changes=proposal.review_changes(),
            evidence_refs=[
                f"dependency-lock:{proposal.lock_ref}",
                f"index-snapshot:{proposal.index_snapshot_ref}",
            ],
            expected_effect=["fetch locked artifacts into quarantine only"],
            risks=[
                "external dependency acquisition requires explicit high-risk authorization",
                "no user data access",
                "no fetched-code execution",
            ],
            command_id=command_id,
            proposal_id=proposal.proposal_id,
        )

    def confirm_persisted_proposal(
        self,
        proposal: DependencyAcquisitionProposal,
        *,
        root: Path | str,
        revision: int,
        fingerprint: str,
        actor_type: str,
        current_context_fingerprint: str | None,
        current_active_head_run_id: str | None,
    ) -> ProposalConfirmation:
        """Use ProposalStore's stale-checking confirmation gate."""

        if not isinstance(proposal, DependencyAcquisitionProposal):
            raise DependencyControlError("proposal must be a DependencyAcquisitionProposal")
        if actor_type not in HUMAN_REVIEWERS:
            raise DependencyControlError("dependency acquisition requires a human confirmation")
        store = ProposalStore(root, create=False)
        latest = store.latest_revision(proposal.proposal_id)
        if not proposal.matches_review(latest):
            raise DependencyControlError("persisted proposal is not bound to this dependency proposal")
        store.confirm(
            proposal.proposal_id,
            reviewed=latest,
            revision=revision,
            fingerprint=fingerprint,
            actor_type=_require_context(actor_type, "actor_type"),
            current_context_fingerprint=current_context_fingerprint,
            current_active_head_run_id=current_active_head_run_id,
        )
        return store.validate_confirmation_preconditions(
            proposal.proposal_id,
            current_context_fingerprint=current_context_fingerprint,
            current_active_head_run_id=current_active_head_run_id,
        )

    def issue_risk_authorization(
        self,
        confirmation: ProposalConfirmation,
        *,
        root: Path | str,
        current_active_head_run_id: str,
        actor_type: str,
        ttl_seconds: int = 300,
    ) -> RiskAuthorization:
        """Issue the existing one-time high-risk grant, but never consume it."""

        if not isinstance(confirmation, ProposalConfirmation) or confirmation.status != "confirmed":
            raise DependencyControlError("a confirmed ProposalConfirmation is required")
        if confirmation.operation_id != DEPENDENCY_ACQUISITION_OPERATION:
            raise DependencyControlError("confirmation is not for dependency acquisition")
        current_active_head_run_id = _require_context(
            current_active_head_run_id,
            "current_active_head_run_id",
        )
        expected_head = confirmation.preconditions.get("active_head_run_id")
        if expected_head != current_active_head_run_id:
            raise DependencyControlError("active head changed before risk authorization")
        try:
            stored = ProposalStore(root, create=False).validate_confirmation_preconditions(
                confirmation.proposal_id,
                current_context_fingerprint=confirmation.preconditions.get(
                    "context_fingerprint"
                ),
                current_active_head_run_id=current_active_head_run_id,
            )
        except (KeyError, OSError, ProposalError, ValueError) as error:
            raise DependencyControlError(
                "durable proposal confirmation is unavailable"
            ) from error
        if (stored != confirmation or stored.actor_type not in HUMAN_REVIEWERS or stored.operation_version != DEPENDENCY_OPERATION_VERSION
                or stored.actor_type != actor_type):
            raise DependencyControlError(
                "risk authorization confirmation does not match the durable proposal"
            )
        return RiskAuthorizationStore(root).issue(
            **_grant_binding(stored),
            actor_type=_require_context(actor_type, "actor_type"),
            ttl_seconds=ttl_seconds,
        )

    def authorize_persisted_proposal(
        self,
        proposal: DependencyAcquisitionProposal,
        *,
        root: Path | str,
        revision: int,
        fingerprint: str,
        actor_type: str,
        current_context_fingerprint: str | None,
        current_active_head_run_id: str | None,
        ttl_seconds: int = 300,
    ) -> DependencyAuthorizationReceipt:
        """Run proposal confirmation and risk issuance as one bounded lifecycle."""

        confirmation = self.confirm_persisted_proposal(
            proposal,
            root=root,
            revision=revision,
            fingerprint=fingerprint,
            actor_type=actor_type,
            current_context_fingerprint=current_context_fingerprint,
            current_active_head_run_id=current_active_head_run_id,
        )
        grant = self.issue_risk_authorization(
            confirmation,
            root=root,
            current_active_head_run_id=str(current_active_head_run_id or ""),
            actor_type=actor_type,
            ttl_seconds=ttl_seconds,
        )
        confirmed = self.confirm(proposal, confirmation_ref=confirmation.fingerprint)
        return DependencyAuthorizationReceipt(
            proposal=confirmed,
            proposal_revision=ProposalStore(root, create=False).latest_revision(
                proposal.proposal_id
            ),
            confirmation=confirmation,
            risk_authorization=grant,
        )


__all__ = [
    "DEPENDENCY_ACQUISITION_OPERATION",
    "DEPENDENCY_OPERATION_VERSION",
    "DependencyAcquisitionControl",
    "DependencyAcquisitionProposal",
    "DependencyAuthorizationReceipt",
    "DependencyControlError",
]
