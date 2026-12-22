"""Deterministic duplicate/conflict records for explicit review."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from ..custom_capability.canonical import domain_digest
from .contracts import DomainMemoryContentRevision, DomainMemoryContractError, MemoryCandidate
from .scope import MemoryScope
from .store import ReviewJournal


class ConflictStoreError(DomainMemoryContractError):
    """The conflict ledger cannot be safely read or written."""


class ConflictStoreConflict(ConflictStoreError):
    """A conflict identity or lifecycle transition was reused incorrectly."""


_STATES = frozenset({"open", "resolved", "ignored"})
_RELATIONS = frozenset({"duplicate", "supersedes", "conflict", "scope_overlap"})


def _id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256 or "/" in value or "\\" in value:
        raise ConflictStoreError(f"{field} must be an opaque bounded ref")
    return value


def _refs(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)) or len(value) > 16:
        raise ConflictStoreError("evidence_refs exceed their bound")
    result = tuple(_id(item, "evidence_ref") for item in value)
    if len(set(result)) != len(result):
        raise ConflictStoreError("evidence_refs must be unique")
    return result


@dataclass(frozen=True, slots=True)
class MemoryConflictRecord:
    conflict_ref: str
    revision: int
    scope: MemoryScope
    left_ref: str
    right_ref: str
    relation: str
    detected_at: str
    status: str
    evidence_refs: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "conflict_ref", _id(self.conflict_ref, "conflict_ref"))
        if not isinstance(self.revision, int) or isinstance(self.revision, bool) or self.revision < 1:
            raise ConflictStoreError("conflict revision must be positive")
        if not isinstance(self.scope, MemoryScope):
            raise ConflictStoreError("conflict scope is required")
        object.__setattr__(self, "left_ref", _id(self.left_ref, "left_ref"))
        object.__setattr__(self, "right_ref", _id(self.right_ref, "right_ref"))
        if self.left_ref == self.right_ref:
            raise ConflictStoreError("conflict endpoints must differ")
        if self.relation not in _RELATIONS:
            raise ConflictStoreError("conflict relation is not registered")
        if not isinstance(self.detected_at, str) or not self.detected_at or len(self.detected_at) > 64:
            raise ConflictStoreError("detected_at is invalid")
        if self.status not in _STATES:
            raise ConflictStoreError("conflict status is not registered")
        object.__setattr__(self, "evidence_refs", _refs(self.evidence_refs))

    def to_dict(self) -> dict[str, Any]:
        return {"contract_version": "memory-conflict/v1", "conflict_ref": self.conflict_ref, "revision": self.revision,
                "scope": self.scope.to_dict(), "left_ref": self.left_ref, "right_ref": self.right_ref,
                "relation": self.relation, "detected_at": self.detected_at, "status": self.status,
                "evidence_refs": list(self.evidence_refs)}

    @classmethod
    def from_dict(cls, value: Any) -> "MemoryConflictRecord":
        expected = {"contract_version", "conflict_ref", "revision", "scope", "left_ref", "right_ref", "relation", "detected_at", "status", "evidence_refs"}
        if not isinstance(value, Mapping) or set(value) != expected or value.get("contract_version") != "memory-conflict/v1":
            raise ConflictStoreError("conflict fields are invalid")
        data = dict(value); data.pop("contract_version")
        data["scope"] = MemoryScope.from_dict(data["scope"])
        return cls(**data)


class ConflictDetector:
    @staticmethod
    def detect(candidate: MemoryCandidate, official: tuple[DomainMemoryContentRevision, ...]) -> tuple[MemoryConflictRecord, ...]:
        if not isinstance(candidate, MemoryCandidate):
            raise ConflictStoreError("candidate is required")
        records: list[MemoryConflictRecord] = []
        candidate_predicates = domain_digest(
            "workbench.domain-memory.conflict-predicates/v1",
            [item.to_dict() for item in candidate.applicability_predicates],
        )
        for content in official:
            if not isinstance(content, DomainMemoryContentRevision) or not content.scope.exact_match(candidate.scope):
                continue
            if content.memory_kind != candidate.memory_kind or set(content.domain_tags) != set(candidate.domain_tags):
                continue
            if domain_digest(
                "workbench.domain-memory.conflict-predicates/v1",
                [item.to_dict() for item in content.applicability_predicates],
            ) != candidate_predicates:
                continue
            relation = "duplicate" if content.compact_lesson == candidate.compact_lesson else "conflict"
            left, right = sorted((candidate.candidate_id, f"{content.memory_id}@{content.revision}"))
            conflict_ref = "conflict-" + domain_digest("workbench.domain-memory.conflict/v1", {"left": left, "right": right, "relation": relation})[:40]
            records.append(MemoryConflictRecord(conflict_ref, 1, candidate.scope, left, right, relation, candidate.created_at, "open", (candidate.created_from_manifest_ref,)))
        return tuple(records)


class ConflictStore(ReviewJournal):
    name = "domain-memory-conflicts"
    error = ConflictStoreError
    records = {"memory_conflict": MemoryConflictRecord}

    identity = "conflict_ref"
    conflict = ConflictStoreConflict
    initial = {"open"}
    transitions = {"open": {"resolved", "ignored"}}

    def transition(self, conflict_ref: str, *, expected_revision: int, status: str) -> MemoryConflictRecord:
        return self._transition(conflict_ref, expected_revision, status)

    def resolve(self, records, *, confirmed):
        with self.review() as (latest, append):
            for record in records:
                current = latest.get(record.conflict_ref)
                if current is None:
                    current = append(record)
                if replace(current, status="open", revision=1) != record or current.status == "ignored":
                    raise ConflictStoreConflict("conflict identity changed or was ignored")
                if current.status == "open":
                    if not confirmed:
                        return False
                    append(replace(current, revision=current.revision + 1, status="resolved"))
            return True


__all__ = ["ConflictDetector", "ConflictStore", "ConflictStoreConflict", "ConflictStoreError", "MemoryConflictRecord"]
