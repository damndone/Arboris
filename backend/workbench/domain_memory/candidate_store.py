"""Separate append-only pending candidate store."""

from __future__ import annotations

from .contracts import DomainMemoryContractError, MemoryCandidate
from .scope import MemoryScope
from .store import ReviewJournal


class MemoryCandidateStoreError(DomainMemoryContractError):
    """The candidate journal cannot be safely read or changed."""


class MemoryCandidateStoreConflict(MemoryCandidateStoreError):
    """Candidate revision or state transition failed."""


_TRANSITIONS = {
    "proposed": {"needs_review", "expired", "rejected"},
    "needs_review": {"approved", "rejected", "expired"},
    "approved": set(),
    "rejected": set(),
    "expired": set(),
}


class MemoryCandidateStore(ReviewJournal):
    name = "domain-memory-candidates"
    error = MemoryCandidateStoreError
    limit = 8 * 1024 * 1024
    key = "candidate"
    records = {"memory_candidate": MemoryCandidate}

    identity = "candidate_id"
    conflict = MemoryCandidateStoreConflict
    initial = {"proposed", "needs_review"}
    transitions = _TRANSITIONS

    def transition(self, candidate_id: str, *, expected_revision: int, status: str) -> MemoryCandidate:
        return self._transition(candidate_id, expected_revision, status)

    def pending(self, requester: MemoryScope) -> tuple[MemoryCandidate, ...]:
        if not isinstance(requester, MemoryScope) or not self.scope.can_read(requester):
            raise MemoryCandidateStoreError("candidate scope mismatch")
        latest = self._read()
        return tuple(sorted((item for item in latest.values() if item.status in {"proposed", "needs_review"}), key=lambda item: item.candidate_id))

    def latest(self, candidate_id: str) -> MemoryCandidate:
        return self._read()[candidate_id]


__all__ = ["MemoryCandidateStore", "MemoryCandidateStoreConflict", "MemoryCandidateStoreError"]
