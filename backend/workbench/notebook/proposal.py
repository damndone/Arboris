"""The typed proposal an option carries, and the draft an agent submits.

Spec §3.2/§3.7: `rationale` and `assumptions` are for humans and take part in no
check whatsoever; what gets executed is only ever the typed proposal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from ..canonical import sha256_canonical
from ..research_contracts import same_request
from ..contracts.common.envelope import OperationRequest
from ..contracts.agent.notebook_option import (
    EvidenceRef,
    ExpectedArtifact,
    MemoryDefaultSource,
    NotebookOptionRevision,
    NotebookOptionRevisionV11,
)
from .errors import OptionRevisionStale

CANONICAL_PROPOSAL_HASH_PREFIX = "prop1:"


@dataclass(frozen=True)
class OptionRevisionPins:
    """The exact option and typed proposal revision the user reviewed."""

    option_revision: int
    proposal_id: str
    proposal_revision: int

    @classmethod
    def from_revision(
        cls, revision: NotebookOptionRevision | NotebookOptionRevisionV11
    ) -> OptionRevisionPins:
        return cls(
            revision.option_revision, revision.typed_proposal_id, revision.typed_proposal_revision
        )

    def require_current(
        self, current: NotebookOptionRevision | NotebookOptionRevisionV11, *, message: str
    ) -> None:
        if self != self.from_revision(current):
            raise OptionRevisionStale(
                message,
                option_id=current.option_id,
                requested_revision=self.option_revision,
                current_revision=current.option_revision,
                reason="proposal_pin_mismatch",
            )


@dataclass(frozen=True)
class TypedProposal:
    """One executable operation, in the shape `operations.py` already validates."""

    proposal_id: str
    operation_id: str
    target: dict[str, Any] = field(default_factory=dict)
    preconditions: dict[str, Any] = field(default_factory=dict)
    changes: dict[str, Any] = field(default_factory=dict)
    operation_version: str = "v1"
    proposal_revision: int = 1
    memory_default_sources: tuple[MemoryDefaultSource, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.memory_default_sources, (tuple, list)):
            raise ValueError("memory_default_sources must be a tuple or list")
        sources = tuple(self.memory_default_sources)
        if any(not isinstance(item, MemoryDefaultSource) for item in sources):
            raise ValueError("memory_default_sources must contain MemoryDefaultSource records")
        if len({(item.memory_id, item.revision, item.target_ref) for item in sources}) != len(sources):
            raise ValueError("memory_default_sources must be unique")
        object.__setattr__(self, "memory_default_sources", sources)

    def to_operation_request(self, *, preconditions=None, evidence_refs=(), expected_effect=(), risks=()):
        return OperationRequest(
            operation_id=self.operation_id, operation_version=self.operation_version, target=self.target,
            preconditions=self.preconditions if preconditions is None else preconditions, changes=self.changes,
            evidence_refs=evidence_refs, expected_effect=expected_effect, risks=risks)

    def request_for_revision(self, revision, *, preconditions=None):
        return self.to_operation_request(
            preconditions=preconditions, evidence_refs=(f"notebook:{revision.notebook_id}:{revision.option_id}",),
            expected_effect=(revision.rationale,), risks=tuple(revision.assumptions))

    def matches_operation(self, operation, *, project_root=None):
        if (self.operation_id, self.operation_version) != (operation.operation_id, operation.operation_version):
            return False
        conditions = dict(operation.preconditions)
        if "active_head_run_id" not in self.preconditions:
            conditions.pop("active_head_run_id", None)
        expected = self.preconditions
        if self.operation_id == "operation.multi_step" and project_root is not None:
            from ..services.research_history import bind_data_inputs

            expected = bind_data_inputs(project_root, self.target, self.changes["steps"], expected)
        return same_request([self.target, expected, self.changes],
            [operation.target, conditions, operation.changes])

    def canonical_hash(self) -> str:
        """Content identity, deliberately excluding `proposal_id`.

        Two drafts that differ only by a freshly generated id are the same
        analysis path; §6's duplicate rule exists to catch exactly that, so the
        id must not be able to disguise it.
        """

        return self._content_hash(legacy=False)

    def verify_hash(self, recorded: str) -> None:
        if self.canonical_hash() == recorded:
            return
        if not self.memory_default_sources and self._content_hash(legacy=True) == recorded:
            return
        raise ValueError("The stored proposal no longer matches its content digest")

    def _content_hash(self, *, legacy):
        payload = {
            "operation_id": self.operation_id, "operation_version": self.operation_version,
            "target": self.target, "preconditions": self.preconditions, "changes": self.changes,
        }
        if not legacy:
            payload["memory_default_sources"] = [item.to_dict() for item in self.memory_default_sources]
        return CANONICAL_PROPOSAL_HASH_PREFIX + sha256_canonical(payload)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "proposal_id": self.proposal_id,
            "proposal_revision": self.proposal_revision,
            "operation_id": self.operation_id,
            "operation_version": self.operation_version,
            "target": dict(self.target),
            "preconditions": dict(self.preconditions),
            "changes": dict(self.changes),
        }
        if self.memory_default_sources:
            payload["memory_default_sources"] = [
                item.to_dict() for item in self.memory_default_sources
            ]
        return payload

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "TypedProposal":
        return cls(
            proposal_id=str(value["proposal_id"]),
            operation_id=str(value["operation_id"]),
            target=dict(value.get("target") or {}),
            preconditions=dict(value.get("preconditions") or {}),
            changes=dict(value.get("changes") or {}),
            operation_version=str(value.get("operation_version", "v1")),
            proposal_revision=int(value.get("proposal_revision", 1)),
            memory_default_sources=tuple(
                MemoryDefaultSource.from_dict(item)
                for item in value.get("memory_default_sources", ())
            ),
        )


@dataclass(frozen=True)
class OptionDraft:
    """What an agent planning pass hands in for one option.

    Note what is absent: `risk_level`, `validation_status`, `freshness_status`
    and the two hashes. Those are derived by the service from the operation
    registry and the compiled context — an agent that could assert them could
    assert itself safe.
    """

    rank: int
    rationale: str
    proposal: TypedProposal
    assumptions: tuple[str, ...] = ()
    expected_artifacts: tuple[ExpectedArtifact, ...] = ()
    option_id: str | None = None
    evidence_refs: tuple[EvidenceRef, ...] = ()
    comparative_claims: tuple[str, ...] = ()
    capability_id: str | None = None
    blocked_reason: str | None = None
    recommendation_decision_id: str | None = None
    recommendation_status: str | None = None


__all__ = ["CANONICAL_PROPOSAL_HASH_PREFIX", "OptionDraft", "OptionRevisionPins", "TypedProposal"]
