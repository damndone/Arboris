"""Explicit, crash-recoverable review job records without a hidden worker."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from ..custom_capability.canonical import domain_digest
from .scope import MemoryScope
from .store import ScopedJournal


class ReviewJobError(ValueError):
    """A review job is malformed or its explicit lifecycle operation is stale."""


_STATES = frozenset({"queued", "running", "completed", "failed"})
_KINDS = frozenset({"candidate", "memory", "conflict"})


def _id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256 or "/" in value or "\\" in value:
        raise ReviewJobError(f"{field} must be an opaque bounded ref")
    return value


def _digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise ReviewJobError(f"{field} must be a lowercase SHA-256 digest")
    return value


@dataclass(frozen=True, slots=True)
class ReviewJobRecord:
    job_id: str
    revision: int
    scope: MemoryScope
    target_kind: str
    target_ref: str
    idempotency_key: str
    state: str
    attempt: int
    scheduled_at: str
    lease_until: str | None
    last_error: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "job_id", _id(self.job_id, "job_id"))
        if not isinstance(self.revision, int) or isinstance(self.revision, bool) or self.revision < 1:
            raise ReviewJobError("job revision must be positive")
        if not isinstance(self.scope, MemoryScope):
            raise ReviewJobError("job scope is required")
        if self.target_kind not in _KINDS:
            raise ReviewJobError("target_kind is not registered")
        object.__setattr__(self, "target_ref", _id(self.target_ref, "target_ref"))
        object.__setattr__(self, "idempotency_key", _digest(self.idempotency_key, "idempotency_key"))
        if self.state not in _STATES:
            raise ReviewJobError("review job state is not registered")
        if not isinstance(self.attempt, int) or isinstance(self.attempt, bool) or self.attempt < 0:
            raise ReviewJobError("job attempt must be non-negative")
        if not isinstance(self.scheduled_at, str) or not self.scheduled_at or len(self.scheduled_at) > 64:
            raise ReviewJobError("scheduled_at is invalid")
        if self.lease_until is not None and (not isinstance(self.lease_until, str) or not self.lease_until or len(self.lease_until) > 64):
            raise ReviewJobError("lease_until is invalid")
        if self.last_error is not None:
            object.__setattr__(self, "last_error", _id(self.last_error, "last_error"))

    def to_dict(self) -> dict[str, Any]:
        return {"contract_version": "review-job/v1", "job_id": self.job_id, "revision": self.revision,
                "scope": self.scope.to_dict(), "target_kind": self.target_kind, "target_ref": self.target_ref,
                "idempotency_key": self.idempotency_key, "state": self.state, "attempt": self.attempt,
                "scheduled_at": self.scheduled_at, "lease_until": self.lease_until, "last_error": self.last_error}

    @classmethod
    def from_dict(cls, value: Any) -> "ReviewJobRecord":
        expected = {"contract_version", "job_id", "revision", "scope", "target_kind", "target_ref", "idempotency_key", "state", "attempt", "scheduled_at", "lease_until", "last_error"}
        if not isinstance(value, Mapping) or set(value) != expected or value.get("contract_version") != "review-job/v1":
            raise ReviewJobError("review job fields are invalid")
        data = dict(value); data.pop("contract_version"); data["scope"] = MemoryScope.from_dict(data["scope"])
        return cls(**data)


class ReviewJobStore(ScopedJournal):
    name = "domain-memory-review-jobs"
    error = ReviewJobError
    records = {"review_job": ReviewJobRecord}

    def append(self, record: ReviewJobRecord, *, enqueue=False) -> ReviewJobRecord:
        if not isinstance(record, ReviewJobRecord) or not record.scope.exact_match(self.scope):
            raise ReviewJobError("job scope does not match store")
        with self._locked_directory() as fd:
            history = self._read_locked(fd)
            matches = [item for item in history if item.job_id == record.job_id or item.idempotency_key == record.idempotency_key]
            if matches:
                current = max(matches, key=lambda item: item.revision)
                if any((item.job_id, item.idempotency_key, item.target_kind, item.target_ref)
                       != (record.job_id, record.idempotency_key, record.target_kind, record.target_ref) for item in matches):
                    raise ReviewJobError("Use a new idempotency key for a different target")
                if enqueue or current == record:
                    return current
                if record.revision != current.revision + 1:
                    raise ReviewJobError("job revisions must be contiguous")
            elif record.revision != 1:
                raise ReviewJobError("job stream must start at revision one")
            self._append_locked(fd, record)
            return record

    def _transition(self, job_id, revision, expected, **changes):
        with self._locked_directory() as fd:
            current = max((item for item in self._read_locked(fd) if item.job_id == job_id),
                          key=lambda item: item.revision, default=None)
            if current is None:
                raise KeyError(job_id)
            if current.revision != revision or current.state != expected:
                raise ReviewJobError(f"job is stale or not {expected}")
            updated = replace(current, revision=revision + 1, attempt=current.attempt + int(expected == "queued"), **changes)
            self._append_locked(fd, updated)
            return updated

    def latest(self, job_id: str) -> ReviewJobRecord:
        history = [item for item in self._read() if item.job_id == job_id]
        if not history:
            raise KeyError(job_id)
        return max(history, key=lambda item: item.revision)

    def by_idempotency(self, key: str) -> ReviewJobRecord | None:
        _digest(key, "idempotency_key")
        history = [item for item in self._read() if item.idempotency_key == key]
        return max(history, key=lambda item: item.revision) if history else None


class ReviewScheduler:
    """Only performs explicit caller-invoked state transitions; no worker thread."""

    def __init__(self, store: ReviewJobStore) -> None:
        self.store = store

    def enqueue(self, *, target_kind: str, target_ref: str, idempotency_key: str, scheduled_at: str) -> ReviewJobRecord:
        job_id = "job-" + domain_digest("workbench.domain-memory.review-job/v1", {"target_kind": target_kind, "target_ref": target_ref, "idempotency_key": idempotency_key})[:40]
        return self.store.append(ReviewJobRecord(job_id, 1, self.store.scope, target_kind, target_ref, idempotency_key, "queued", 0, scheduled_at, None, None), enqueue=True)

    def claim(self, job_id: str, *, expected_revision: int, lease_until: str) -> ReviewJobRecord:
        return self.store._transition(job_id, expected_revision, "queued", state="running", lease_until=lease_until, last_error=None)

    def recover(self, job_id: str, *, expected_revision: int) -> ReviewJobRecord:
        return self.store._transition(job_id, expected_revision, "running", state="queued", lease_until=None, last_error="recovered_after_restart")

    def complete(self, job_id: str, *, expected_revision: int) -> ReviewJobRecord:
        return self.store._transition(job_id, expected_revision, "running", state="completed", lease_until=None)


__all__ = ["ReviewJobError", "ReviewJobRecord", "ReviewJobStore", "ReviewScheduler"]
