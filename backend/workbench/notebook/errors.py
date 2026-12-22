"""Structured notebook/option failures.

Every error carries a stable `code` and a `details` mapping, because the HTTP
layer and the UI both have to distinguish "this option is out of date" from
"this option was never valid" — a generic 400 would collapse them.
"""

from __future__ import annotations

from typing import Any


from ..repository.notebooks import NotebookOptionError, NotebookNotFound


class OptionNotFound(NotebookOptionError):
    code = "OPTION_NOT_FOUND"
    status_code = 404


class NotebookRunFamilyImmutable(NotebookOptionError):
    """spec §2.3: `notebook.run_family_id` cannot change after creation."""

    code = "NOTEBOOK_RUN_FAMILY_IMMUTABLE"
    status_code = 409


class OptionBatchInvalid(NotebookOptionError):
    """A generation batch violated §6. The specific rule is in `code`.

    The code is per-instance rather than per-class because the caller reacts the
    same way to all of them (regenerate), while a human debugging a bad agent
    needs to know which of the four rules it broke.
    """

    code = "OPTION_BATCH_INVALID"
    status_code = 422

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message, **details)
        self.code = code


class OptionValidationFailed(NotebookOptionError):
    """spec §7: an option whose proposal fails its operation validator is refused
    at creation time rather than stored and apologised for days later."""

    code = "OPTION_VALIDATION_FAILED"
    status_code = 422

    @classmethod
    def for_draft(cls, draft, message, code, detail):
        return cls(message, option_id=draft.option_id, operation_id=draft.proposal.operation_id,
                   validation_issues=[{"code": code, "detail": str(detail)}])


class OptionRevisionStale(NotebookOptionError):
    """spec §3.3/§4.2 — the fail-closed execution gate."""

    code = "OPTION_REVISION_STALE"
    status_code = 409

    @classmethod
    def for_revision(cls, revision, message, *, reason):
        return cls(message, option_id=revision.option_id, option_revision=revision.option_revision, reason=reason)


class OptionNotRevalidatable(NotebookOptionError):
    """Only a stale option that is still open can be revalidated as stored."""

    code = "OPTION_NOT_REVALIDATABLE"
    status_code = 409


class OptionLegacyUnverified(NotebookOptionError):
    """A v1.0 option cannot enter the evidence-backed materialization path."""

    code = "OPTION_LEGACY_UNVERIFIED"
    status_code = 409


class OptionMaterializationRequired(NotebookOptionError):
    """A v1.1 option needs a persisted, bound OptionMaterialization record."""

    code = "OPTION_MATERIALIZATION_REQUIRED"
    status_code = 409


class OptionExecutionReceiptRequired(NotebookOptionError):
    """A bound capability may complete only from server-owned CF4 facts."""

    code = "OPTION_EXECUTION_RECEIPT_REQUIRED"
    status_code = 409


class OptionClientExecutionFactsForbidden(NotebookOptionError):
    """The public completion route cannot accept caller-authored run facts."""

    code = "NOTEBOOK_CLIENT_EXECUTION_FACTS_FORBIDDEN"
    status_code = 409


class OptionExecutionGatewayUnavailable(NotebookOptionError):
    """Explicit execution confirmation has no trusted gateway on this host."""

    code = "OPTION_EXECUTION_GATEWAY_UNAVAILABLE"
    status_code = 409


class OptionMaterializationFailed(NotebookOptionError):
    """A selected evidence-backed option cannot produce a valid Draft."""

    code = "OPTION_MATERIALIZATION_FAILED"
    status_code = 422


class OptionLifecycleTransitionInvalid(NotebookOptionError):
    code = "OPTION_LIFECYCLE_TRANSITION_INVALID"
    status_code = 409


class ArtifactSchemaContractUnsupported(NotebookOptionError):
    """spec §5.3 — `schema_ref` is refused, never silently ignored."""

    code = "ARTIFACT_SCHEMA_CONTRACT_UNSUPPORTED"
    status_code = 422


class ArtifactNotDeclarable(NotebookOptionError):
    """spec §5.4 — a required artifact must come from the published vocabulary."""

    code = "ARTIFACT_REQUIRED_NOT_DECLARABLE"
    status_code = 422


class ArtifactContractEmpty(NotebookOptionError):
    """An option must name at least one artifact that makes its result auditable."""

    code = "ARTIFACT_CONTRACT_EMPTY"
    status_code = 422


__all__ = [
    "OptionNotRevalidatable",
    "ArtifactContractEmpty",
    "ArtifactNotDeclarable",
    "ArtifactSchemaContractUnsupported",
    "NotebookNotFound",
    "NotebookOptionError",
    "NotebookRunFamilyImmutable",
    "OptionBatchInvalid",
    "OptionClientExecutionFactsForbidden",
    "OptionExecutionReceiptRequired",
    "OptionExecutionGatewayUnavailable",
    "OptionLifecycleTransitionInvalid",
    "OptionLegacyUnverified",
    "OptionMaterializationRequired",
    "OptionMaterializationFailed",
    "OptionNotFound",
    "OptionRevisionStale",
    "OptionValidationFailed",
]
