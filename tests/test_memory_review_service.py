from __future__ import annotations

from pathlib import Path

import pytest

from workbench.domain_memory.candidate_store import MemoryCandidateStore
from workbench.domain_memory.conflicts import ConflictStore
from workbench.domain_memory.contracts import DomainMemoryApprovalRecord, DomainMemoryValidityRecord
from workbench.domain_memory.curator_runtime import CuratorRuntime
from workbench.domain_memory.preferences import DomainMemoryPreferences, resolve_preferences
from workbench.domain_memory.review_service import MemoryReviewService, MemoryReviewServiceError
from workbench.domain_memory.scope import MemoryScope
from workbench.domain_memory.service import DomainMemoryService
from workbench.domain_memory.store import DomainMemoryStore

from test_memory_curator_contracts import _summary
from test_memory_conflicts import _content


SCOPE = MemoryScope("ns-a", "profile-a", "user-a", "org-a", "private", "user")


def _services(tmp_path: Path) -> tuple[DomainMemoryService, MemoryCandidateStore, ConflictStore]:
    candidates = MemoryCandidateStore(tmp_path, SCOPE)
    service = DomainMemoryService(DomainMemoryStore(tmp_path, SCOPE), candidates)
    conflicts = ConflictStore(tmp_path, SCOPE)
    runtime = CuratorRuntime(candidates)
    runtime.generate(_summary(), resolve_preferences(SCOPE, DomainMemoryPreferences(cross_project_domain_memory_iteration=True)))
    candidate = candidates.latest(next(iter({item.candidate_id for item in candidates.pending(SCOPE)})))
    assert candidate.status == "needs_review"
    return service, candidates, conflicts


def test_archive_size_limit_checks_the_entire_confirmation_before_writing(tmp_path):
    from dataclasses import replace

    from test_domain_memory_retrieval import _store
    from workbench.domain_memory.confirmation import MemoryMutationConfirmationRegistry

    store = _store(tmp_path)
    candidates = MemoryCandidateStore(tmp_path, SCOPE)
    review = MemoryReviewService(DomainMemoryService(store, candidates), candidates, ConflictStore(tmp_path, SCOPE))
    ids = ["memory-1", "memory-2"]
    content = store.append_content(replace(store.get_content(ids[0], 1), memory_id=ids[1]))
    store.append_approval(replace(store.current_approval(ids[0]), memory_id=ids[1], approval_ref="approval-2",
                                  content_hash=content.content_hash))
    store.append_validity(replace(store.current_validity(ids[0]), memory_id=ids[1], approval_ref="approval-2"))
    receipts = MemoryMutationConfirmationRegistry()
    before = store.journal_path.read_bytes()
    store.limit = len(before) + len(before.rstrip(b"\n").rsplit(b"\n", 1)[1]) + 100
    with pytest.raises(ValueError):
        review.archive(ids, confirmations=receipts, receipt=receipts.issue(review.archive_intent(ids)).receipt,
                       effective_at="2026-07-28T00:00:00Z")
    assert store.journal_path.read_bytes() == before, "Never archive a prefix of the user's confirmed targets"
    assert len(store.active_contents()) == 2


def test_explicit_rejection_does_not_create_official_memory(tmp_path: Path) -> None:
    service, candidates, conflicts = _services(tmp_path)
    review = MemoryReviewService(service, candidates, conflicts)
    candidate = candidates.pending(SCOPE)[0]
    result = review.reject_candidate(candidate.candidate_id, expected_revision=candidate.revision, actor_id="user-a")
    assert result.status == "rejected"
    assert service.store.list_content() == ()


def test_conflict_requires_explicit_resolution_and_approval_works_when_iteration_is_off(tmp_path: Path) -> None:
    service, candidates, conflicts = _services(tmp_path)
    review = MemoryReviewService(service, candidates, conflicts)
    candidate = candidates.pending(SCOPE)[0]
    official = _content(candidate.compact_lesson)
    service.store.append_content(official)
    approval = DomainMemoryApprovalRecord("approval-official", official.memory_id, official.revision, official.content_hash, SCOPE, "user-a", "2026-07-27T00:00:00Z", None, None, 1)
    service.store.append_approval(approval)
    service.store.append_validity(DomainMemoryValidityRecord("approval-official", official.memory_id, official.revision, 1, 1, "active", "2026-07-27T00:00:00Z", "approved", "user-review", ("review-1",)))
    with pytest.raises(ValueError, match="CONFLICT_REVIEW_REQUIRED"):
        service.approve_candidate(
            candidate.candidate_id, expected_revision=candidate.revision, approver_id="user-a",
            approved_at="2026-07-27T00:00:00Z", review_after="2026-12-01T00:00:00Z",
            global_preferences=DomainMemoryPreferences(),
        )
    with pytest.raises(MemoryReviewServiceError, match="CONFLICT_REVIEW_REQUIRED"):
        review.approve_candidate(
            candidate.candidate_id, expected_revision=candidate.revision, actor_id="user-a",
            approved_at="2026-07-27T00:00:00Z", review_after="2026-12-01T00:00:00Z",
        )
    # An explicit conflict resolution is required; approval remains a user review action,
    # independent of the candidate-generation iteration switch.
    result = review.approve_candidate(
        candidate.candidate_id, expected_revision=candidate.revision, actor_id="user-a",
        approved_at="2026-07-27T00:00:00Z", review_after="2026-12-01T00:00:00Z", resolve_conflicts=True,
    )
    assert result.content.memory_id.startswith("memory-")
    assert service.store.current_validity(result.content.memory_id) == result.validity


@pytest.mark.parametrize("failure", ["memory_approval", "memory_candidate", "memory_validity"])
def test_retry_interrupted_review_is_bound_to_one_candidate_and_grant(tmp_path, monkeypatch, failure):
    service, candidates, conflicts = _services(tmp_path)
    review = MemoryReviewService(service, candidates, conflicts)
    candidate = candidates.pending(SCOPE)[0]
    actor = dict(actor_id="user-a", approved_at="2026-07-27T00:00:00Z")
    request = dict(candidate_id=candidate.candidate_id, expected_revision=candidate.revision,
                   review_after="2026-12-01T00:00:00Z", **actor)
    target = candidates if failure == "memory_candidate" else service.store
    original = target._publish_locked

    def interrupt(fd, events):
        for index, (kind, _) in enumerate(events):
            if kind == failure:
                if index:
                    original(fd, events[:index])
                raise OSError("interrupted write")
        return original(fd, events)

    with monkeypatch.context() as fault:
        fault.setattr(target, "_publish_locked", interrupt)
        with pytest.raises(ValueError):
            review.approve_candidate(**request)
    assert not service.store.active_contents(), "Publish only after recording the candidate approval"
    with pytest.raises(ValueError):
        review.restore_memory("memory-" + candidate.candidate_id, **actor, evidence_ref="review-2")
    with pytest.raises(ValueError):
        review.approve_candidate(**{**request, "actor_id": "different"})
    result = review.approve_candidate(**request)
    assert candidates.latest(candidate.candidate_id).status == "approved"
    assert service.store.active_contents() == (result.content,)
    assert len(service.store.journal_path.read_bytes().splitlines()) == 3
    review.change_memory_state(result.content.memory_id, expected_approval_ref=result.approval.approval_ref,
                               expected_validity_revision=1, state="archived", actor_id="user-a", effective_at="2026-07-30T00:00:00Z")
    with pytest.raises(ValueError):
        review.approve_candidate(**request)
    assert not service.store.active_contents(), "A repeated approval cannot restore archived content"


def test_legacy_pending_candidate_cannot_reactivate_archived_content(tmp_path):
    service, candidates, conflicts = _services(tmp_path)
    review = MemoryReviewService(service, candidates, conflicts)
    candidate = candidates.pending(SCOPE)[0]
    pending = candidates.journal_path.read_bytes()
    args = dict(candidate_id=candidate.candidate_id, expected_revision=candidate.revision, actor_id="user-a",
                approved_at="2026-07-27T00:00:00Z", review_after="2026-12-01T00:00:00Z")
    result = review.approve_candidate(**args)
    candidates.journal_path.write_bytes(pending)
    review.change_memory_state(result.content.memory_id, expected_approval_ref=result.approval.approval_ref,
                               expected_validity_revision=1, state="archived", actor_id="user-a", effective_at="2026-07-28T00:00:00Z")
    with pytest.raises(ValueError):
        review.approve_candidate(**args)
    assert not service.store.active_contents(), "Never supersede an archived grant to repair the candidate journal"


def test_stale_then_restore_uses_new_approval_and_current_grant(tmp_path: Path) -> None:
    service, candidates, conflicts = _services(tmp_path)
    review = MemoryReviewService(service, candidates, conflicts)
    candidate = candidates.pending(SCOPE)[0]
    approved = review.approve_candidate(candidate.candidate_id, expected_revision=candidate.revision, actor_id="user-a", approved_at="2026-07-27T00:00:00Z", review_after="2026-12-01T00:00:00Z")
    stale = review.change_memory_state(approved.content.memory_id, expected_approval_ref=approved.approval.approval_ref, expected_validity_revision=1, state="stale", actor_id="user-a", effective_at="2026-07-28T00:00:00Z")
    restored = review.restore_memory(approved.content.memory_id, actor_id="user-a", approved_at="2026-07-29T00:00:00Z", evidence_ref="review-2")
    assert stale.state == "stale"
    assert restored.approval.approval_ref != approved.approval.approval_ref
    assert restored.validity.state == "active"
    assert service.store.current_approval(approved.content.memory_id) == restored.approval
    review.change_memory_state(approved.content.memory_id, expected_approval_ref=restored.approval.approval_ref,
                               expected_validity_revision=1, state="archived", actor_id="user-a", effective_at="2026-07-30T00:00:00Z")
    with pytest.raises(ValueError):
        review.restore_memory(approved.content.memory_id, actor_id="user-a", approved_at="2026-07-29T00:00:00Z", evidence_ref="review-2")
    assert not service.store.active_contents(), "A restored grant must not outlive its next archive"
