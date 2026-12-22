"""Network-separated dependency preparation service for the CF2 boundary."""

from __future__ import annotations

import hashlib
import io
import os
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from ..custom_capability.canonical import domain_digest
from .bundle_admission import AdmissionError, BundleAdmissionController
from .bundle_assembler import BundleAssemblyError, BundleAssembler, BundleCandidate
from .contracts import _digest, _plain, _text
from .dependency_contract import (
    BuildEvidence, BundleAdmission, DependencyLock, DependencyPreparationError, DependencyRequirement,
    QuarantineBuild, SupplyChainAttestation, SupplyChainAttestationError, SupplyChainReport, SupplyChainVerification,
)
from .dependency_control import DependencyAuthorizationReceipt, DependencyControlError
from .dependency_fetch import FetchPolicy, FetchWorker, FetchWorkerError
from .dependency_resolver import (
    DependencyResolutionError,
    DependencyResolutionPolicy,
    DependencyResolver,
    IndexSnapshot,
)
from .dependency_store import DependencyStore, DependencyStoreError
from .wheel_inspection import (
    WheelInspectionError, inspect_wheel_bytes, installed_members, sealed_files, wheel_members,
)


class SupplyChainVerifier(Protocol):
    def verify(
        self,
        *,
        attestation: "SupplyChainAttestation",
        build: "QuarantineBuild",
    ) -> "SupplyChainVerification": ...


@dataclass(frozen=True, slots=True)
class DependencyPreparation:
    lock: DependencyLock
    bundle: BundleCandidate
    admission: BundleAdmission
    quarantine_build: "QuarantineBuild | None" = None

    @property
    def content_digest(self) -> str:
        return domain_digest(
            "workbench.capability_factory.dependency_preparation/v1",
            {
                "lock": _plain(self.lock),
                "bundle": _plain(self.bundle),
                "admission": _plain(self.admission),
                "quarantine_build_ref": (
                    self.quarantine_build.content_digest
                    if self.quarantine_build is not None
                    else None
                ),
            },
        )


class OfflineRuntimeBuilder:
    """Extract locked wheels into a bounded, no-hook, read-only tree."""

    _MAX_TOTAL_BYTES = 256 * 1024 * 1024
    _MAX_COMPRESSION_RATIO = 100
    _verified = None

    def build(
        self,
        *,
        lock: DependencyLock,
        bundle: BundleCandidate,
        artifacts: dict[str, bytes],
        root: Path | str,
    ) -> QuarantineBuild:
        if not isinstance(lock, DependencyLock) or not isinstance(bundle, BundleCandidate):
            raise DependencyPreparationError("lock and bundle are required for quarantine build")
        if bundle.lock_ref != lock.content_digest:
            raise DependencyPreparationError("bundle is bound to another lock")
        destination = Path(root)
        if not destination.is_absolute():
            raise DependencyPreparationError("quarantine build root must be an absolute non-symlink path")
        self._assert_no_symlink_ancestors(destination)
        destination.mkdir(parents=True, exist_ok=True)
        if destination.is_symlink() or not destination.is_dir():
            raise DependencyPreparationError("quarantine build root is not a directory")
        expected_members: dict[str, dict[str, str | int]] = {}
        total_bytes = 0
        directories = {destination}
        try:
            for requirement in lock.requirements:
                raw = artifacts.get(requirement.artifact_digest)
                if not isinstance(raw, bytes):
                    raise DependencyPreparationError("locked artifact bytes are missing for quarantine build")
                report = inspect_wheel_bytes(raw, expected_digest=requirement.artifact_digest)
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    declared = wheel_members(archive)
                    for member in archive.infolist():
                        if member.is_dir():
                            continue
                        if member.filename in expected_members:
                            raise DependencyPreparationError("dependency tree contains duplicate file paths")
                        mode = (member.external_attr >> 16) & 0o170000
                        if mode not in {0, 0o100000} or ".." in member.filename.split("/") or member.filename.startswith("/"):
                            raise DependencyPreparationError("dependency tree contains an unsafe member")
                        if member.compress_size == 0 and member.file_size:
                            raise DependencyPreparationError("dependency tree contains a compression bomb")
                        if member.compress_size and member.file_size / member.compress_size > self._MAX_COMPRESSION_RATIO:
                            raise DependencyPreparationError("dependency tree compression ratio exceeds the policy")
                        total_bytes += member.file_size
                        if total_bytes > self._MAX_TOTAL_BYTES:
                            raise DependencyPreparationError("dependency tree exceeds the policy size limit")
                        target = destination / member.filename
                        parent = target.parent
                        self._assert_no_symlink_ancestors(parent, stop=destination)
                        parent.mkdir(parents=True, exist_ok=True)
                        self._assert_no_symlink_ancestors(target, stop=destination)
                        directories.update(destination / p for p in target.relative_to(destination).parents)
                        payload = archive.read(member)
                        digest = hashlib.sha256(payload).hexdigest()
                        if declared[member.filename] != (digest, len(payload)):
                            raise DependencyPreparationError("wheel RECORD does not match archive content")
                        if target.exists():
                            if (
                                target.is_symlink()
                                or not target.is_file()
                                or target.stat().st_nlink != 1
                                or target.read_bytes() != payload
                            ):
                                raise DependencyPreparationError(
                                    "dependency tree existing file does not match the locked artifact"
                                )
                        else:
                            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                            if hasattr(os, "O_NOFOLLOW"):
                                flags |= os.O_NOFOLLOW
                            try:
                                descriptor = os.open(target, flags, 0o600)
                            except OSError as error:
                                raise DependencyPreparationError("dependency tree file cannot be created safely") from error
                            with os.fdopen(descriptor, "wb") as handle:
                                handle.write(payload)
                        os.chmod(target, 0o444, follow_symlinks=False)
                        expected_members[member.filename] = {
                            "path": member.filename,
                            "digest": digest,
                            "size": len(payload),
                            "distribution": report.distribution,
                            "version": report.version,
                        }
            manifest_ref = self._manifest_ref(bundle.bundle_ref, [expected_members[k] for k in sorted(expected_members)])
            sbom_ref = domain_digest(
                "workbench.capability_factory.sbom/v1",
                {
                    "bundle_ref": bundle.bundle_ref,
                    "packages": [
                        {
                            "distribution": item.distribution,
                            "version": item.version,
                            "artifact_ref": item.artifact_digest,
                        }
                        for item in lock.requirements
                    ],
                    "tree_manifest_ref": manifest_ref,
                },
            )
            for directory in sorted(directories, key=lambda item: len(item.parts), reverse=True):
                os.chmod(directory, 0o555, follow_symlinks=False)
            build = QuarantineBuild(
                lock_ref=lock.content_digest,
                bundle_ref=bundle.bundle_ref,
                tree_manifest_ref=manifest_ref,
                sbom_ref=sbom_ref,
                root=destination,
            )
            self.require_sealed(build, lock)
            return build
        except (OSError, zipfile.BadZipFile, WheelInspectionError) as error:
            raise DependencyPreparationError("offline quarantine assembly failed") from error

    @staticmethod
    def _manifest_ref(bundle_ref, members):
        return domain_digest("workbench.capability_factory.installation_tree_manifest/v1",
                             {"bundle_ref": bundle_ref, "members": members})

    def require_sealed(self, build: QuarantineBuild, lock: DependencyLock) -> None:
        def files():
            return sealed_files(build.root, max_bytes=self._MAX_TOTAL_BYTES, packages=len(lock.requirements))

        def snapshot():
            return {name: stamp for name, stamp, _ in files()}

        try:
            self._assert_no_symlink_ancestors(build.root)
            if build.lock_ref != lock.content_digest:
                raise DependencyPreparationError("installation tree belongs to another lock")
            stamps = snapshot()
            if stamps and self._verified == (build, stamps):
                return
            members = installed_members(files())
            if self._manifest_ref(build.bundle_ref, members) != build.tree_manifest_ref or stamps != snapshot():
                raise DependencyPreparationError("installation-tree manifest does not match the sealed build")
            self._verified = build, stamps
        except (OSError, ValueError) as error:
            raise DependencyPreparationError("cannot verify installation-tree manifest") from error

    @staticmethod
    def _assert_no_symlink_ancestors(path: Path, *, stop: Path | None = None) -> None:
        current = path
        stop = stop.resolve() if stop is not None else None
        while True:
            if current.is_symlink():
                raise DependencyPreparationError("dependency tree contains a symlink path")
            if stop is not None and current == stop:
                return
            parent = current.parent
            if parent == current:
                return
            current = parent


class DependencyService:
    """Resolve and quarantine bytes without fetching, installing, or importing.

    The caller supplies an immutable index snapshot and already-fetched bytes.
    That keeps the network boundary outside this service and makes the result
    safe to hand to an offline validation stage.
    """

    def __init__(
        self,
        *,
        resolver: DependencyResolver | None = None,
        assembler: BundleAssembler | None = None,
        admission: BundleAdmissionController | None = None,
        store: DependencyStore | None = None,
        fetcher: FetchWorker | None = None,
        builder: OfflineRuntimeBuilder | None = None,
        supply_chain_verifier: SupplyChainVerifier | None = None,
    ) -> None:
        self.resolver = resolver or DependencyResolver()
        self.assembler = assembler or BundleAssembler()
        self.admission = admission or BundleAdmissionController()
        self.store = store or DependencyStore()
        self.fetcher = fetcher or FetchWorker()
        self.builder = builder or OfflineRuntimeBuilder()
        self.supply_chain_verifier = supply_chain_verifier

    def prepare_quarantine(
        self,
        *,
        requirements: tuple[DependencyRequirement, ...],
        snapshot: IndexSnapshot,
        policy: DependencyResolutionPolicy,
        artifacts: dict[str, bytes],
    ) -> DependencyPreparation:
        try:
            lock = self.resolver.resolve(
                requirements=requirements,
                snapshot=snapshot,
                policy=policy,
            )
            return self._assemble_locked(lock=lock, artifacts=artifacts, reuse=False)
        except DependencyResolutionError as error:
            raise DependencyPreparationError(str(error)) from error

    def fetch_and_prepare(
        self,
        *,
        requirements: tuple[DependencyRequirement, ...],
        snapshot: IndexSnapshot,
        policy: DependencyResolutionPolicy,
        fetch_policy: FetchPolicy,
        quarantine_root: Path | str,
        authorization_receipt: object,
        authorization_root: Path | str,
    ) -> DependencyPreparation:
        """Fetch exact lock members, then hand only quarantined bytes to assembly.

        Resolution happens before any network call.  Each URL comes from the
        immutable index snapshot matched by the exact requirement; the fetcher
        independently rechecks the HTTPS origin, digest, size, and quarantine
        identity.  Assembly remains offline and does not receive a URL,
        transport, or executable installation hook.
        """

        if not isinstance(fetch_policy, FetchPolicy):
            raise DependencyPreparationError("fetch_policy must be a FetchPolicy")
        try:
            lock = self.resolver.resolve(
                requirements=requirements,
                snapshot=snapshot,
                policy=policy,
            )
            if not set(fetch_policy.allowed_origins) <= set(policy.allowed_origins):
                raise DependencyPreparationError(
                    "fetch policy is broader than the approved resolver policy"
                )
            if not isinstance(authorization_receipt, DependencyAuthorizationReceipt):
                raise DependencyPreparationError("dependency fetch requires a confirmed authorization receipt")
            authorization_receipt.consume_for_fetch(
                root=authorization_root, lock=lock, snapshot_ref=snapshot.snapshot_ref,
            )
            artifacts: dict[str, bytes] = {}
            for requirement in lock.requirements:
                candidates = [
                    item
                    for item in snapshot.artifacts
                    if item.distribution == requirement.distribution
                    and item.version == requirement.version
                    and item.artifact_digest == requirement.artifact_digest
                    and item.python_tag == requirement.python_tag
                    and item.platform_tag == requirement.platform_tag
                    and self._origin(item.url) == self._origin(requirement.index_origin)
                ]
                if len(candidates) != 1:
                    raise DependencyPreparationError(
                        f"requirement {requirement.distribution} has no unique fetch candidate"
                    )
                artifact = self.fetcher.fetch(
                    url=candidates[0].url,
                    expected_digest=requirement.artifact_digest,
                    policy=fetch_policy,
                    quarantine_root=quarantine_root,
                )
                artifacts[requirement.artifact_digest] = artifact.path.read_bytes()
            preparation = self._assemble_locked(lock=lock, artifacts=artifacts)
            build = self.builder.build(
                lock=preparation.lock,
                bundle=preparation.bundle,
                artifacts=artifacts,
                root=Path(quarantine_root) / "tree",
            )
            self.store.put_quarantine_build(build)
            return DependencyPreparation(
                lock=preparation.lock,
                bundle=preparation.bundle,
                admission=preparation.admission,
                quarantine_build=build,
            )
        except DependencyPreparationError:
            raise
        except (
            DependencyControlError,
            DependencyResolutionError,
            BundleAssemblyError,
            AdmissionError,
            DependencyStoreError,
            FetchWorkerError,
        ) as error:
            raise DependencyPreparationError(str(error)) from error

    def _assemble_locked(
        self,
        *,
        lock: DependencyLock,
        artifacts: dict[str, bytes],
        reuse: bool = True,
    ) -> DependencyPreparation:
        try:
            bundle = self.assembler.assemble(lock=lock, artifacts=artifacts)
            existing = self.store.find_bundle(bundle.bundle_ref)
            history = self.store.admission_history(bundle.bundle_ref)
            if history or existing is not None:
                if (
                    not history or existing != bundle or history[0].validity_ref != bundle.bundle_ref
                    or (not reuse and history[-1].status != "quarantined")
                    or self.store.get_lock(bundle.lock_ref) != lock
                ):
                    raise DependencyPreparationError("persisted dependency bundle history is inconsistent")
                self.admission.restore(history)
                return DependencyPreparation(lock=lock, bundle=bundle, admission=history[-1])
            self.store.put_lock(lock)
            self.store.put_bundle(bundle)
            admission = self.admission.quarantine(bundle_ref=bundle.bundle_ref, publish=self.store.append_admission)
            return DependencyPreparation(lock=lock, bundle=bundle, admission=admission)
        except (BundleAssemblyError, AdmissionError, DependencyStoreError) as error:
            raise DependencyPreparationError(str(error)) from error

    @staticmethod
    def _origin(url: str) -> str:
        parsed = urlsplit(url)
        return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")

    def require_quarantine(self, preparation: DependencyPreparation) -> None:
        """Verify the persisted sources and the attached tree before a scanner sees either."""
        build = preparation.quarantine_build
        if build is None:
            raise SupplyChainAttestationError("supply-chain validation requires an isolated build")
        evidence = build.evidence()
        try:
            persisted = self.store.get_quarantine_build(build.bundle_ref, root=build.root)
            bundle, lock = self._build_sources(evidence)
            history = self.store.admission_history(bundle.bundle_ref)
            if (
                not history or persisted != build or bundle != preparation.bundle or lock != preparation.lock
                or history[-1] != preparation.admission or history[-1].status != "quarantined"
            ):
                raise SupplyChainAttestationError("quarantine build binding is stale")
            self.admission.restore(history)
        except (DependencyStoreError, AdmissionError) as error:
            raise SupplyChainAttestationError("quarantine build is not durably bound to the dependency store") from error
        self.builder.require_sealed(build, lock)

    def mark_validated(
        self,
        preparation: DependencyPreparation,
        *,
        attestation: SupplyChainAttestation,
    ) -> DependencyPreparation:
        """Advance quarantine only after exact external supply-chain checks."""

        if not isinstance(preparation, DependencyPreparation):
            raise SupplyChainAttestationError("preparation must be a DependencyPreparation")
        if not isinstance(attestation, SupplyChainAttestation):
            raise SupplyChainAttestationError("attestation must be a SupplyChainAttestation")
        build = preparation.quarantine_build
        if build is None:
            raise SupplyChainAttestationError("supply-chain validation requires an isolated build")
        evidence = build.evidence()
        if attestation.bundle_ref != preparation.bundle.bundle_ref or not attestation.matches(evidence):
            raise SupplyChainAttestationError("supply-chain attestation is bound to another build")
        self._require_checks_passed(attestation)
        verifier = self.supply_chain_verifier
        if verifier is None:
            raise SupplyChainAttestationError("trusted supply-chain verifier is unavailable")
        self.require_quarantine(preparation)
        self._require_reports(attestation, evidence)
        try:
            verification = verifier.verify(attestation=attestation, build=build)
        except Exception as error:
            raise SupplyChainAttestationError("trusted supply-chain verifier failed") from error
        if not isinstance(verification, SupplyChainVerification):
            raise SupplyChainAttestationError("trusted supply-chain verifier returned an invalid decision")
        if verification.status != "passed":
            raise SupplyChainAttestationError("trusted supply-chain verifier blocked the bundle")
        verification.assert_current()
        self.builder.require_sealed(build, preparation.lock)
        if not verification.matches(attestation, evidence):
            raise SupplyChainAttestationError("supply-chain verification is bound to another attestation or build")
        try:
            self.store.put_supply_chain_attestation(attestation)
            self.store.put_supply_chain_verification(verification, bundle_ref=build.bundle_ref)
            admission = self.admission.mark_validated(
                bundle_ref=preparation.bundle.bundle_ref,
                validation_ref=attestation.content_digest,
                publish=self.store.append_admission,
            )
        except (AdmissionError, DependencyStoreError) as error:
            raise SupplyChainAttestationError(str(error)) from error
        return DependencyPreparation(
            lock=preparation.lock,
            bundle=preparation.bundle,
            admission=admission,
            quarantine_build=build,
        )

    def assert_execution_bundle(
        self,
        bundle_ref: str,
        *,
        now: datetime | None = None,
    ) -> None:
        """Require a fully scanned and admitted bundle before execution.

        This is intentionally a read-only final gate.  It does not assemble,
        fetch, install, or import anything.  The trusted execution gateway
        calls it after resolving the exact dispatch binding and before canary,
        reservation, or process creation.
        """

        self._reviewed_verification(bundle_ref, expected="admitted", now=now)

    def admit_execution_bundle(
        self,
        bundle_ref: str,
        *,
        scope: str,
    ) -> BundleAdmission:
        """Record the explicit final CF2 admission consumed by the gateway.

        Validation and supply-chain scanning deliberately stop at ``validated``.
        This separate server-side operation is the only transition to
        ``admitted`` and binds that transition to the persisted verification
        digest.  It does not install, import, or spawn anything.
        """

        scope = _text(scope, "scope")
        verification = self._reviewed_verification(bundle_ref, expected="validated")
        try:
            admission = self.admission.admit(
                bundle_ref=bundle_ref,
                scope=scope,
                validity_ref=verification.content_digest,
                publish=self.store.append_admission,
            )
        except (AdmissionError, DependencyStoreError) as error:
            raise DependencyPreparationError(str(error)) from error
        return admission

    def _build_sources(self, build: BuildEvidence) -> tuple[BundleCandidate, DependencyLock]:
        bundle = self.store.get_bundle(build.bundle_ref)
        lock = self.store.get_lock(bundle.lock_ref)
        if bundle.lock_ref != build.lock_ref or bundle.artifact_refs != tuple(
            item.artifact_digest for item in lock.requirements
        ):
            raise DependencyStoreError("quarantine build, lock and bundle do not agree")
        return bundle, lock

    def _reviewed_verification(
        self, bundle_ref: str, *, expected: str, now: datetime | None = None,
    ) -> SupplyChainVerification:
        bundle_ref = _digest(bundle_ref, "bundle_ref")
        try:
            build = self.store.get_build_evidence(bundle_ref)
            self._build_sources(build)
            attestation = self.store.get_supply_chain_attestation(bundle_ref)
            verification = self.store.get_supply_chain_verification(attestation.content_digest)
        except DependencyStoreError as error:
            stage = "execution" if expected == "admitted" else "scoped admission"
            raise DependencyPreparationError(f"dependency bundle is not ready for {stage}") from error
        if verification.status != "passed":
            raise DependencyPreparationError("dependency bundle supply-chain verification did not pass")
        if not verification.matches(attestation, build):
            raise DependencyPreparationError("dependency bundle verification does not match the build")
        self._require_checks_passed(attestation)
        self._require_reports(attestation, build)
        verification.assert_current(now=now)
        try:
            history = self.store.admission_history(bundle_ref)
            if not history or history[-1].status != expected:
                if expected == "validated":
                    raise DependencyPreparationError("only a validated dependency bundle can be admitted")
                raise DependencyPreparationError("dependency bundle has not reached scoped admission")
            if (
                len(history) < 2 or history[0].validity_ref != bundle_ref
                or history[1].validity_ref != attestation.content_digest
                or expected == "admitted" and history[-1].validity_ref != verification.content_digest
            ):
                raise DependencyPreparationError("dependency bundle admission is not bound to current verification")
            self.admission.restore(history)
        except (AdmissionError, DependencyStoreError) as error:
            raise DependencyPreparationError("dependency bundle admission history is invalid") from error
        return verification

    @staticmethod
    def _require_checks_passed(attestation: SupplyChainAttestation) -> None:
        if attestation.license_status != "passed" or attestation.vulnerability_status != "passed":
            raise SupplyChainAttestationError("bundle cannot be validated before supply-chain checks pass")

    def _require_reports(self, attestation: SupplyChainAttestation, build: BuildEvidence) -> None:
        build_ref = build.content_digest
        for kind, reference in (
            ("license", attestation.license_report_ref), ("vulnerability", attestation.vulnerability_report_ref),
        ):
            if reference is None:
                raise SupplyChainAttestationError(f"passed {kind} status requires a trusted report")
            try:
                report = self.store.get_supply_chain_report(reference)
            except DependencyStoreError as error:
                raise SupplyChainAttestationError(f"{kind} report is not trusted or was not persisted") from error
            if (
                report.report_kind != kind or report.status != "passed"
                or report.build_ref != build_ref or report.sbom_ref != build.sbom_ref
                or report.authority_ref != attestation.authority_ref or report.content_digest != reference
            ):
                raise SupplyChainAttestationError(f"{kind} report is bound to another build or authority")


__all__ = [
    "DependencyPreparation",
    "DependencyPreparationError",
    "DependencyService",
    "OfflineRuntimeBuilder",
    "QuarantineBuild",
    "SupplyChainAttestation",
    "SupplyChainAttestationError",
    "SupplyChainReport",
    "SupplyChainVerification",
    "SupplyChainVerifier",
]
