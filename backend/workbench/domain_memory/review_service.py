"""Explicit candidate and approved-memory review lifecycle."""

from __future__ import annotations

from dataclasses import dataclass

from ..canonical import sha256_canonical
from .confirmation import MemoryMutationIntent
from .candidate_store import MemoryCandidateStore, MemoryCandidateStoreConflict
from .conflicts import ConflictStore
from .contracts import DomainMemoryValidityRecord, memory_time
from .preferences import DomainMemoryPreferences
from .service import CandidateApprovalResult, DomainMemoryService


class MemoryReviewServiceError(ValueError):
    """A review action is stale, conflicted, or not explicitly authorized."""


@dataclass(frozen=True, slots=True)
class ReviewStateResult:
    candidate_id: str
    revision: int
    status: str


class MemoryReviewService:
    def __init__(self, memory_service: DomainMemoryService, candidate_store: MemoryCandidateStore, conflict_store: ConflictStore) -> None:
        self.memory_service = memory_service
        self.candidate_store = candidate_store
        self.conflict_store = conflict_store

    def reject_candidate(self, candidate_id: str, *, expected_revision: int, actor_id: str) -> ReviewStateResult:
        if not actor_id:
            raise MemoryReviewServiceError("review actor is required")
        try:
            item = self.candidate_store.transition(candidate_id, expected_revision=expected_revision, status="rejected")
        except (KeyError, MemoryCandidateStoreConflict) as error:
            raise MemoryReviewServiceError("DOMAIN_MEMORY_CANDIDATE_STALE") from error
        return ReviewStateResult(item.candidate_id, item.revision, item.status)

    def approve_candidate(
        self, candidate_id: str, *, expected_revision: int, actor_id: str, approved_at: str | None, review_after: str | None,
        resolve_conflicts: bool = False,
    ) -> CandidateApprovalResult:
        try:
            return self.memory_service.approve_candidate(
                candidate_id, expected_revision=expected_revision, approver_id=actor_id, approved_at=approved_at,
                review_after=review_after, global_preferences=DomainMemoryPreferences(),
                conflict_store=self.conflict_store, resolve_conflicts=resolve_conflicts,
            )
        except (KeyError, ValueError) as error:
            raise MemoryReviewServiceError(str(error)) from error

    def change_memory_state(
        self, memory_id: str, *, expected_approval_ref: str, expected_validity_revision: int,
        state: str, actor_id: str, effective_at: str,
    ) -> DomainMemoryValidityRecord:
        with self.memory_service.store.transaction() as (snapshot, append):
            validity = snapshot.current_validity(memory_id)
            if validity is None or validity.approval_ref != expected_approval_ref or validity.validity_revision != expected_validity_revision:
                raise MemoryReviewServiceError("DOMAIN_MEMORY_APPROVAL_STALE")
            return append(("memory_validity", self._deactivate(validity, state, actor_id, effective_at)))

    @staticmethod
    def _deactivate(validity, state, actor_id, effective_at):
        if state not in {"stale", "archived"} or not actor_id:
            raise MemoryReviewServiceError("DOMAIN_MEMORY_REVIEW_STATE_INVALID")
        return DomainMemoryValidityRecord(
            approval_ref=validity.approval_ref, memory_id=validity.memory_id, content_revision=validity.content_revision,
            validity_revision=validity.validity_revision + 1, control_sequence=validity.control_sequence,
            state=state, effective_at=effective_at, reason=f"explicit review by {actor_id}", authority="user-review", evidence_refs=(actor_id,),
        )

    def _archive_intent(self, snapshot, memory_ids):
        if not memory_ids or len(set(memory_ids)) != len(memory_ids) or any(not key or len(key) > 256 for key in memory_ids):
            raise MemoryReviewServiceError("memory ids must be unique bounded values")
        refs = []
        for key in memory_ids:
            validity = snapshot.current_validity(key)
            if validity is None:
                raise MemoryReviewServiceError("one or more requested memories are not active")
            refs.append(sha256_canonical([snapshot.approvals[key].to_dict(), validity.to_dict()]))
        return MemoryMutationIntent("archive_memories", self.memory_service.store.scope.scope_ref, 0, tuple(sorted(refs)))

    def archive_intent(self, memory_ids):
        return self._archive_intent(self.memory_service.store.snapshot(), memory_ids)

    def archive(self, memory_ids, *, confirmations, receipt, effective_at):
        with self.memory_service.store.transaction() as (snapshot, append):
            confirmations.consume(receipt, self._archive_intent(snapshot, memory_ids))
            append(*(("memory_validity", self._deactivate(snapshot.current_validity(key), "archived", "local-user", effective_at))
                     for key in memory_ids))

    def restore_memory(self, memory_id: str, *, actor_id: str, approved_at: str, evidence_ref: str) -> CandidateApprovalResult:
        if not actor_id:
            raise MemoryReviewServiceError("review actor is required")
        with self.memory_service.store.transaction() as (snapshot, append):
            current = snapshot.approvals.get(memory_id)
            if current and snapshot.latest_validity(memory_id) is None:
                current = snapshot.grants.get(current.supersedes_approval_ref)
            previous = snapshot.validity.get(current.approval_ref) if current else None
            if previous is None or previous.state not in {"stale", "archived"}:
                raise MemoryReviewServiceError("DOMAIN_MEMORY_APPROVAL_REQUIRED")
            if memory_time(approved_at) <= memory_time(previous.effective_at) or (memory_id, evidence_ref) in snapshot.restorations:
                raise MemoryReviewServiceError("DOMAIN_MEMORY_APPROVAL_STALE")
            content = snapshot.contents[memory_id, current.content_revision]
            new_approval = type(current)(
                approval_ref=f"approval-{memory_id}-restore-{current.grant_control_sequence + 1}", memory_id=memory_id,
                content_revision=content.revision, content_hash=content.content_hash, scope=content.scope,
                approver_id=actor_id, approved_at=approved_at, expected_current_approval_ref=current.approval_ref,
                supersedes_approval_ref=current.approval_ref, grant_control_sequence=current.grant_control_sequence + 1,
            )
            new_validity = DomainMemoryValidityRecord(
                approval_ref=new_approval.approval_ref, memory_id=memory_id, content_revision=content.revision,
                validity_revision=1, control_sequence=new_approval.grant_control_sequence, state="active",
                effective_at=approved_at, reason="explicit restore review", authority="user-review", evidence_refs=(evidence_ref,),
            )
            append(("memory_approval", new_approval), ("memory_validity", new_validity))
            return CandidateApprovalResult(content, new_approval, new_validity)


__all__ = ["MemoryReviewService", "MemoryReviewServiceError", "ReviewStateResult"]
