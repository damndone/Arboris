"""Immutable dependency and bundle-admission contracts for CF2."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..custom_capability.canonical import domain_digest
from .contracts import _digest, _plain, _positive_int, _text


class DependencyContractError(ValueError):
    """Raised when a dependency reference is mutable or unsafe."""


_DISTRIBUTION = re.compile(r"^[A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*$")
_EXACT_VERSION = re.compile(r"^[0-9]+(?:\.[0-9]+){2,3}(?:[-.][A-Za-z0-9]+)*$")
_STATUS = frozenset({"quarantined", "validated", "admitted", "rejected", "revoked"})
_SCOPES = frozenset({"project", "profile", "global"})


def _origin(value: Any) -> str:
    text = _text(value, "index_origin")
    parsed = urlsplit(text)
    if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
        raise DependencyContractError("index_origin must be an https origin without query or fragment")
    return text.rstrip("/")


@dataclass(frozen=True, slots=True)
class DependencyRequirement:
    distribution: str
    version: str
    artifact_digest: str
    python_tag: str
    platform_tag: str
    index_origin: str

    def __post_init__(self) -> None:
        distribution = _text(self.distribution, "distribution")
        if not _DISTRIBUTION.fullmatch(distribution):
            raise DependencyContractError("distribution has an invalid normalized name")
        object.__setattr__(self, "distribution", distribution.lower().replace("_", "-").replace(".", "-"))
        version = _text(self.version, "version")
        if not _EXACT_VERSION.fullmatch(version):
            raise DependencyContractError("version must be an exact pinned version")
        object.__setattr__(self, "version", version)
        try:
            object.__setattr__(self, "artifact_digest", _digest(self.artifact_digest, "artifact_digest"))
        except ValueError as error:
            raise DependencyContractError(str(error)) from error
        object.__setattr__(self, "python_tag", _text(self.python_tag, "python_tag"))
        object.__setattr__(self, "platform_tag", _text(self.platform_tag, "platform_tag"))
        object.__setattr__(self, "index_origin", _origin(self.index_origin))

    @property
    def content_digest(self) -> str:
        return domain_digest("workbench.capability_factory.dependency_requirement/v1", _plain(self))


@dataclass(frozen=True, slots=True)
class DependencyLock:
    lock_id: str
    revision: int
    requirements: tuple[DependencyRequirement, ...]
    resolver_policy_digest: str
    python_version: str
    operating_system: str
    architecture: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "lock_id", _text(self.lock_id, "lock_id"))
        object.__setattr__(self, "revision", _positive_int(self.revision, "revision"))
        requirements = tuple(self.requirements)
        if not requirements or any(not isinstance(item, DependencyRequirement) for item in requirements):
            raise DependencyContractError("requirements must contain DependencyRequirement values")
        identities = {(item.distribution, item.version) for item in requirements}
        if len(identities) != len(requirements):
            raise DependencyContractError("dependency lock contains duplicate distributions")
        object.__setattr__(self, "requirements", requirements)
        try:
            object.__setattr__(self, "resolver_policy_digest", _digest(self.resolver_policy_digest, "resolver_policy_digest"))
        except ValueError as error:
            raise DependencyContractError(str(error)) from error
        object.__setattr__(self, "python_version", _text(self.python_version, "python_version"))
        object.__setattr__(self, "operating_system", _text(self.operating_system, "operating_system"))
        object.__setattr__(self, "architecture", _text(self.architecture, "architecture"))

    @property
    def content_digest(self) -> str:
        return domain_digest("workbench.capability_factory.dependency_lock/v1", _plain(self))


@dataclass(frozen=True, slots=True)
class BundleAdmission:
    bundle_ref: str
    status: str
    scope: str
    validity_ref: str
    reason_code: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "bundle_ref", _digest(self.bundle_ref, "bundle_ref"))
        if self.status not in _STATUS:
            raise DependencyContractError("unsupported bundle admission status")
        if self.scope not in _SCOPES:
            raise DependencyContractError("unsupported bundle admission scope")
        object.__setattr__(self, "validity_ref", _digest(self.validity_ref, "validity_ref"))
        object.__setattr__(self, "reason_code", _text(self.reason_code, "reason_code"))

    @property
    def content_digest(self) -> str:
        return domain_digest("workbench.capability_factory.bundle_admission/v1", _plain(self))


class DependencyPreparationError(ValueError):
    """Raised when a locked dependency cannot reach quarantine."""


class SupplyChainAttestationError(DependencyPreparationError):
    """Raised when a bundle lacks server-bound license or vulnerability facts."""


def _utc_timestamp(value: object, field: str) -> datetime:
    """Accept one canonical UTC timestamp for scanner freshness decisions."""

    if not isinstance(value, str) or not value.endswith("Z") or len(value) > 64:
        raise SupplyChainAttestationError(f"{field} must be a canonical UTC timestamp")
    try:
        parsed = datetime.fromisoformat(f"{value[:-1]}+00:00")
    except ValueError as error:
        raise SupplyChainAttestationError(f"{field} must be a canonical UTC timestamp") from error
    if parsed.tzinfo != timezone.utc or parsed.isoformat().replace("+00:00", "Z") != value:
        raise SupplyChainAttestationError(f"{field} must be a canonical UTC timestamp")
    return parsed


def _require_non_placeholder_digest(value: str, field: str) -> str:
    if len(set(value)) == 1:
        raise SupplyChainAttestationError(f"{field} cannot be a placeholder reference")
    return value


@dataclass(frozen=True, slots=True)
class BuildEvidence:
    """The durable identity of a build, independent of a runtime path."""

    lock_ref: str
    bundle_ref: str
    tree_manifest_ref: str
    sbom_ref: str
    license_status: str
    vulnerability_status: str

    def __post_init__(self) -> None:
        for field in ("lock_ref", "bundle_ref", "tree_manifest_ref", "sbom_ref"):
            _digest(getattr(self, field), field)
        if self.license_status != "not_assessed" or self.vulnerability_status != "not_assessed":
            raise DependencyPreparationError("untrusted quarantine checks cannot claim assessed status")

    @property
    def content_digest(self) -> str:
        return domain_digest("workbench.capability_factory.quarantine_build/v1", _plain(self))


@dataclass(frozen=True, slots=True)
class QuarantineBuild:
    """A read-only dependency tree assembled without importing wheel code."""

    lock_ref: str
    bundle_ref: str
    tree_manifest_ref: str
    sbom_ref: str
    root: Path
    license_status: str = "not_assessed"
    vulnerability_status: str = "not_assessed"

    def __post_init__(self) -> None:
        self.evidence()
        root = Path(self.root)
        if not root.is_absolute() or root.is_symlink() or not root.is_dir():
            raise DependencyPreparationError("quarantine build root is not a sealed directory")
        object.__setattr__(self, "root", root)

    def evidence(self) -> BuildEvidence:
        return BuildEvidence(
            self.lock_ref, self.bundle_ref, self.tree_manifest_ref, self.sbom_ref,
            self.license_status, self.vulnerability_status,
        )

    @property
    def content_digest(self) -> str:
        return self.evidence().content_digest


@dataclass(frozen=True, slots=True)
class SupplyChainAttestation:
    """External scanner result bound to one exact quarantine build.

    The Workbench does not infer license or vulnerability status from a wheel;
    a trusted scanner supplies these bounded report references.  ``passed`` is
    therefore an attestation input, never a claim emitted by the fetcher.
    """

    bundle_ref: str
    tree_manifest_ref: str
    sbom_ref: str
    license_status: str
    vulnerability_status: str
    authority_ref: str
    license_report_ref: str | None = None
    vulnerability_report_ref: str | None = None

    def __post_init__(self) -> None:
        for field in ("bundle_ref", "tree_manifest_ref", "sbom_ref", "authority_ref"):
            object.__setattr__(self, field, _digest(getattr(self, field), field))
        _require_non_placeholder_digest(self.authority_ref, "authority_ref")
        for field in ("license_status", "vulnerability_status"):
            if getattr(self, field) not in {"passed", "blocked", "not_assessed"}:
                raise SupplyChainAttestationError(f"{field} status is unsupported")
        for field in ("license_report_ref", "vulnerability_report_ref"):
            value = getattr(self, field)
            if value is not None:
                object.__setattr__(self, field, _digest(value, field))
                _require_non_placeholder_digest(getattr(self, field), field)
        if self.license_status == "passed" and self.license_report_ref is None:
            raise SupplyChainAttestationError("passed license status requires a report")
        if self.vulnerability_status == "passed" and self.vulnerability_report_ref is None:
            raise SupplyChainAttestationError("passed vulnerability status requires a report")

    def matches(self, build: BuildEvidence) -> bool:
        return (
            self.bundle_ref == build.bundle_ref and self.tree_manifest_ref == build.tree_manifest_ref
            and self.sbom_ref == build.sbom_ref
        )

    @property
    def content_digest(self) -> str:
        return domain_digest(
            "workbench.capability_factory.supply_chain_attestation/v1",
            _plain(self),
        )


@dataclass(frozen=True, slots=True)
class SupplyChainVerification:
    """Server-owned decision from a configured scanner authority."""

    authority_ref: str
    decision_ref: str
    status: str
    attestation_ref: str
    build_ref: str
    issued_at: str
    valid_until: str
    advisory_snapshot_ref: str

    def __post_init__(self) -> None:
        for field in (
            "authority_ref",
            "decision_ref",
            "attestation_ref",
            "build_ref",
            "advisory_snapshot_ref",
        ):
            object.__setattr__(self, field, _digest(getattr(self, field), field))
        _require_non_placeholder_digest(self.authority_ref, "authority_ref")
        _require_non_placeholder_digest(self.decision_ref, "decision_ref")
        _require_non_placeholder_digest(self.advisory_snapshot_ref, "advisory_snapshot_ref")
        if self.status not in {"passed", "blocked"}:
            raise SupplyChainAttestationError("supply-chain verification status is unsupported")
        issued_at = _utc_timestamp(self.issued_at, "issued_at")
        valid_until = _utc_timestamp(self.valid_until, "valid_until")
        if valid_until <= issued_at:
            raise SupplyChainAttestationError("supply-chain verification validity window is invalid")

    def matches(self, attestation: SupplyChainAttestation, build: BuildEvidence) -> bool:
        return (
            attestation.matches(build) and self.authority_ref == attestation.authority_ref
            and self.attestation_ref == attestation.content_digest and self.build_ref == build.content_digest
        )

    @property
    def validity_seconds(self) -> int:
        return int(
            (_utc_timestamp(self.valid_until, "valid_until") - _utc_timestamp(self.issued_at, "issued_at"))
            .total_seconds()
        )

    def assert_current(self, *, now: datetime | None = None) -> None:
        """Fail closed when the scanner result is future-dated or expired."""

        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            raise SupplyChainAttestationError("supply-chain verification clock must be timezone-aware")
        current = current.astimezone(timezone.utc)
        issued_at = _utc_timestamp(self.issued_at, "issued_at")
        valid_until = _utc_timestamp(self.valid_until, "valid_until")
        if current < issued_at:
            raise SupplyChainAttestationError("supply-chain verification is not current yet")
        if current >= valid_until:
            raise SupplyChainAttestationError("supply-chain verification freshness has expired")

    @property
    def content_digest(self) -> str:
        return domain_digest(
            "workbench.capability_factory.supply_chain_verification/v1",
            _plain(self),
        )


@dataclass(frozen=True, slots=True)
class SupplyChainReport:
    """Immutable, trusted-verifier input for one license or vulnerability fact."""

    report_kind: str
    build_ref: str
    sbom_ref: str
    authority_ref: str
    status: str
    evidence_ref: str

    def __post_init__(self) -> None:
        if self.report_kind not in {"license", "vulnerability"}:
            raise SupplyChainAttestationError("supply-chain report kind is unsupported")
        for field in ("build_ref", "sbom_ref", "authority_ref", "evidence_ref"):
            object.__setattr__(self, field, _digest(getattr(self, field), field))
            _require_non_placeholder_digest(getattr(self, field), field)
        if self.status not in {"passed", "blocked"}:
            raise SupplyChainAttestationError("supply-chain report status is unsupported")

    @property
    def content_digest(self) -> str:
        return domain_digest(
            "workbench.capability_factory.supply_chain_report/v1",
            _plain(self),
        )


__all__ = [
    "BuildEvidence", "BundleAdmission", "DependencyContractError", "DependencyLock",
    "DependencyPreparationError", "DependencyRequirement", "QuarantineBuild",
    "SupplyChainAttestation", "SupplyChainAttestationError", "SupplyChainReport",
    "SupplyChainVerification",
]
