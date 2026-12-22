"""Control-plane service: candidate iteration and bounded memory retrieval."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping

from .candidate_store import MemoryCandidateStore
from .conflicts import ConflictDetector, ConflictStore
from .contracts import DomainMemoryApprovalRecord, DomainMemoryContentRevision, DomainMemoryValidityRecord, MemoryCandidate
from .preferences import DomainMemoryPreferences, DomainMemoryRequestOverride, EffectiveDomainMemoryPreferences, resolve_preferences
from .retrieval import DomainMemoryRetrieval, retrieve_domain_memory
from .scope import MemoryScope
from .store import DomainMemoryStore


class DomainMemoryServiceError(ValueError):
    """A memory operation is disabled, stale, or otherwise not authorized."""


@dataclass(frozen=True, slots=True)
class CandidateApprovalResult:
    content: DomainMemoryContentRevision
    approval: DomainMemoryApprovalRecord
    validity: DomainMemoryValidityRecord


class DomainMemoryService:
    """Memory is a hint provider only; this service has no execution dependency."""

    def __init__(self, store: DomainMemoryStore, candidate_store: MemoryCandidateStore) -> None:
        self.store = store
        self.candidate_store = candidate_store

    def effective_preferences(
        self, global_preferences: DomainMemoryPreferences, override: DomainMemoryRequestOverride | None = None
    ) -> EffectiveDomainMemoryPreferences:
        return resolve_preferences(self.store.scope, global_preferences, override)

    def retrieve(
        self, *, requester: MemoryScope, global_preferences: DomainMemoryPreferences, facts: Mapping[str, Any], now: str,
        override: DomainMemoryRequestOverride | None = None, max_entries: int = 8, max_bytes: int = 8192,
        vocabulary_version: str | None = None,
    ) -> DomainMemoryRetrieval:
        effective = self.effective_preferences(global_preferences, override)
        return retrieve_domain_memory(
            self.store, requester=requester, preferences=effective, facts=facts, now=now,
            max_entries=max_entries, max_bytes=max_bytes, vocabulary_version=vocabulary_version,
        )

    def create_candidate(
        self, candidate: MemoryCandidate, *, global_preferences: DomainMemoryPreferences,
        override: DomainMemoryRequestOverride | None = None,
    ) -> MemoryCandidate:
        effective = self.effective_preferences(global_preferences, override)
        if not effective.iteration:
            raise DomainMemoryServiceError("DOMAIN_MEMORY_DISABLED: iteration is off")
        if not candidate.scope.exact_match(self.store.scope):
            raise DomainMemoryServiceError("DOMAIN_MEMORY_SCOPE_MISMATCH")
        if candidate.revision != 1 or candidate.status not in self.candidate_store.initial:
            raise DomainMemoryServiceError("DOMAIN_MEMORY_APPROVAL_REQUIRED")
        return self.candidate_store.append(candidate)

    def review_queue(self, requester: MemoryScope) -> tuple[MemoryCandidate, ...]:
        if not self.store.scope.exact_match(requester) or not self.candidate_store.scope.exact_match(requester):
            raise DomainMemoryServiceError("DOMAIN_MEMORY_SCOPE_MISMATCH")
        with self.candidate_store.review() as (latest, _):
            if not latest:
                return ()
            snapshot = self.store.snapshot()
            queue = []
            for key in sorted(latest):
                item = latest[key]
                memory_id = "memory-" + key
                approval = snapshot.approvals.get(memory_id)
                if item.status == "proposed" or item.status == "needs_review" and approval is None:
                    queue.append(item)
                elif approval and item.status in {"needs_review", "approved"}:
                    validity = snapshot.latest_validity(memory_id)
                    if validity is None or item.status == "needs_review" and validity.state == "active":
                        queue.append(replace(item, status="approved"))
            return tuple(queue)

    def approve_candidate(
        self, candidate_id: str, *, expected_revision: int, approver_id: str, approved_at: str | None,
        review_after: str | None, global_preferences: DomainMemoryPreferences, override: DomainMemoryRequestOverride | None = None,
        conflict_store: ConflictStore | None = None, resolve_conflicts: bool = False,
    ) -> CandidateApprovalResult:
        self.effective_preferences(global_preferences, override)
        with self.candidate_store.review() as (latest, decide):
            candidate = latest.get(candidate_id)
            if candidate is None or candidate.status in {"rejected", "expired"}:
                raise DomainMemoryServiceError("DOMAIN_MEMORY_CANDIDATE_NOT_PENDING")
            if not candidate.scope.exact_match(self.store.scope):
                raise DomainMemoryServiceError("DOMAIN_MEMORY_SCOPE_MISMATCH")
            retry = candidate.status == "approved"
            resume = approved_at is None and review_after is None
            if type(expected_revision) is not int or candidate.revision != expected_revision + int(retry and not resume):
                raise DomainMemoryServiceError("DOMAIN_MEMORY_CANDIDATE_STALE")
            if not retry and candidate.status != "needs_review":
                raise DomainMemoryServiceError("DOMAIN_MEMORY_APPROVAL_REQUIRED")
            with self.store.transaction() as (snapshot, append):
                result = self._prepare_approval(candidate, snapshot, approver_id, approved_at, review_after)
                memory_id = result.content.memory_id
                current = snapshot.approvals.get(memory_id)
                if (current or retry or resume) and current != result.approval:
                    raise DomainMemoryServiceError("DOMAIN_MEMORY_CANDIDATE_STALE")
                validity = snapshot.latest_validity(memory_id)
                if validity:
                    if retry or validity != result.validity:
                        raise DomainMemoryServiceError("DOMAIN_MEMORY_CANDIDATE_STALE")
                    decide(replace(candidate, revision=candidate.revision + 1, status="approved"))
                    return result
                conflicts = ConflictDetector.detect(candidate, snapshot.approved_contents(active_only=True))
                if conflicts and (not conflict_store or not conflict_store.resolve(conflicts, confirmed=resolve_conflicts is True)):
                    raise DomainMemoryServiceError("DOMAIN_MEMORY_CONFLICT_REVIEW_REQUIRED")
                append(("memory_content", result.content), ("memory_approval", result.approval))
                if not retry:
                    decide(replace(candidate, revision=candidate.revision + 1, status="approved"))
                append(("memory_validity", result.validity))
                return result

    @staticmethod
    def _prepare_approval(candidate, snapshot, approver_id, approved_at, review_after):
        memory_id = "memory-" + candidate.candidate_id
        current = snapshot.approvals.get(memory_id)
        latest = snapshot.latest.get(memory_id)
        if approved_at is None and review_after is None and current:
            approved_at, review_after = current.approved_at, latest.review_after
        if not approved_at or not review_after:
            raise DomainMemoryServiceError("DOMAIN_MEMORY_APPROVAL_REQUIRED")
        if current:
            if latest.revision != current.content_revision:
                raise DomainMemoryServiceError("DOMAIN_MEMORY_CANDIDATE_STALE")
            current = snapshot.grants.get(current.supersedes_approval_ref)
        revision = latest.revision if latest else 1
        content = DomainMemoryContentRevision(
            memory_id=memory_id, revision=revision, scope=candidate.scope,
            domain_tags=candidate.domain_tags, memory_kind=candidate.memory_kind,
            applicability_predicates=candidate.applicability_predicates, compact_lesson=candidate.compact_lesson,
            recommended_effect_kind=candidate.recommended_effect_kind, recommended_target_refs=candidate.recommended_target_refs,
            source_summary_refs=candidate.source_summary_refs, evidence_status="observed_once", review_after=review_after,
            supersedes_revision=revision - 1 if revision > 1 else None, conflicts_with=(), created_by=approver_id,
            apply_mode=candidate.apply_mode, vocabulary_version=candidate.vocabulary_version,
            verifier=candidate.verifier, last_validated_at=candidate.last_validated_at, expires_at=candidate.expires_at,
        )
        if latest is not None and latest != content:
            raise DomainMemoryServiceError("DOMAIN_MEMORY_CANDIDATE_STALE")
        approval = DomainMemoryApprovalRecord(
            approval_ref=f"approval-{candidate.candidate_id}-{revision}", memory_id=content.memory_id,
            content_revision=content.revision, content_hash=content.content_hash, scope=content.scope,
            approver_id=approver_id, approved_at=approved_at,
            expected_current_approval_ref=current.approval_ref if current else None,
            supersedes_approval_ref=current.approval_ref if current else None,
            grant_control_sequence=current.grant_control_sequence + 1 if current else 1,
        )
        validity = DomainMemoryValidityRecord(
            approval_ref=approval.approval_ref, memory_id=content.memory_id, content_revision=content.revision,
            validity_revision=1, control_sequence=approval.grant_control_sequence, state="active",
            effective_at=approved_at, reason="explicit user approval", authority="user-review", evidence_refs=(candidate.created_from_manifest_ref,),
        )
        return CandidateApprovalResult(content, approval, validity)


__all__ = ["CandidateApprovalResult", "DomainMemoryService", "DomainMemoryServiceError"]
