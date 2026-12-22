"""Append-only content-addressed storage for the CF2 preparation boundary."""

from __future__ import annotations

import fcntl
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any

from ..jsonl_store import parse_jsonl
from .bundle_admission import AdmissionError, BundleAdmissionController
from .bundle_assembler import BundleCandidate
from .contracts import _digest, _plain
from .dependency_contract import (
    BuildEvidence, BundleAdmission, DependencyLock, DependencyRequirement, QuarantineBuild,
    SupplyChainAttestation, SupplyChainReport, SupplyChainVerification,
)


class DependencyStoreError(ValueError):
    """Raised when an immutable dependency record cannot be stored or read."""


@dataclass(frozen=True, slots=True)
class _Record:
    directory: str
    tag: str
    field: str
    model: type
    reference: str
    by_digest: bool = False

    def check(self, item: Any) -> None:
        if type(item) is not self.model:
            raise DependencyStoreError(f"only {self.model.__name__} records can be stored")

    def key(self, item: Any) -> str:
        return item.content_digest if self.by_digest else getattr(item, self.reference)

    def encode(self, item: Any) -> dict[str, Any]:
        self.check(item)
        return {"record_type": self.tag, "content_digest": item.content_digest, self.field: _plain(item)}

    def decode(self, raw: dict[str, Any], reference: str) -> Any:
        try:
            payload = raw[self.field]
            if self.model is DependencyLock:
                requirements = tuple(DependencyRequirement(**row) for row in payload["requirements"])
                payload = {**payload, "requirements": requirements}
            item = self.model(**payload)
            if self.key(item) != reference or self.encode(item) != raw:
                raise DependencyStoreError(f"{self.tag} reference does not match content")
            return item
        except (KeyError, TypeError, ValueError) as error:
            raise DependencyStoreError(f"{self.tag} record is corrupt") from error


_LOCK = _Record("locks", "dependency_lock", "lock", DependencyLock, "lock_ref", by_digest=True)
_BUNDLE = _Record("bundles", "bundle_candidate", "bundle", BundleCandidate, "bundle_ref")
_BUILD = _Record("quarantine-builds", "quarantine_build", "build", BuildEvidence, "bundle_ref")
_REPORT = _Record("supply-chain-reports", "supply_chain_report", "report", SupplyChainReport, "report_ref", by_digest=True)
_ATTESTATION = _Record("supply-chain", "supply_chain_attestation", "attestation", SupplyChainAttestation, "bundle_ref")
_VERIFICATION = _Record(
    "supply-chain-verifications", "supply_chain_verification", "verification", SupplyChainVerification, "attestation_ref",
)
_ADMISSION = _Record("admissions", "bundle_admission", "admission", BundleAdmission, "bundle_ref")
_KINDS = frozenset(r.directory for r in (_LOCK, _BUNDLE, _BUILD, _REPORT, _ATTESTATION, _VERIFICATION, _ADMISSION))


class DependencyStore:
    """Persist metadata without persisting or importing executable artifacts.

    ``root=None`` keeps the small unit-test/in-process mode. A project root
    enables append-only JSONL records, so a fresh service instance can rebuild
    the same lock, bundle, and admission history. The content digest is always
    checked when reading; disk mutation cannot silently rebind a reference.
    """

    def __init__(self, root: Path | str | None = None, *, create: bool = True) -> None:
        self.root = Path(root) if root is not None else None
        if self.root is not None:
            if not self.root.is_absolute():
                raise DependencyStoreError("persistent dependency store root must be absolute")
            self._assert_no_symlink_ancestors(self.root)
            if create:
                self.root.mkdir(parents=True, exist_ok=True)
            elif self.root.is_symlink():
                raise DependencyStoreError("persistent dependency store root cannot be a symlink")
        self._records: dict[tuple[_Record, str], Any] = {}
        self._admissions: dict[str, list[BundleAdmission]] = {}
        self._roots: dict[str, Path] = {}
        self._lock = RLock()

    def _put(self, spec: _Record, item: Any) -> Any:
        spec.check(item)
        reference = spec.key(item)
        with self._lock:
            if self.root is None:
                if self._records.setdefault((spec, reference), item) != item:
                    raise DependencyStoreError(f"{spec.tag} reference is already bound")
                return item
            record = spec.encode(item)
            self._put_once(spec.directory, reference, record)
            return self._get(spec, reference)

    def _get(self, spec: _Record, reference: str, *, optional: bool = False) -> Any:
        reference = _digest(reference, spec.reference)
        with self._lock:
            try:
                if self.root is None:
                    if optional:
                        return self._records.get((spec, reference))
                    return self._records[spec, reference]
                raw = self._read_single(spec.directory, reference, optional=optional)
                return None if raw is None else spec.decode(raw, reference)
            except (KeyError, OSError, TypeError, ValueError) as error:
                raise DependencyStoreError(f"{spec.tag} is missing or corrupt") from error

    def put_lock(self, lock: DependencyLock) -> DependencyLock:
        return self._put(_LOCK, lock)

    def get_lock(self, reference: str) -> DependencyLock:
        return self._get(_LOCK, reference)

    def put_bundle(self, bundle: BundleCandidate) -> BundleCandidate:
        return self._put(_BUNDLE, bundle)

    def find_bundle(self, reference: str) -> BundleCandidate | None:
        return self._get(_BUNDLE, reference, optional=True)

    def get_bundle(self, reference: str) -> BundleCandidate:
        return self._get(_BUNDLE, reference)

    def put_quarantine_build(self, build: QuarantineBuild) -> QuarantineBuild:
        if type(build) is not QuarantineBuild:
            raise DependencyStoreError("only QuarantineBuild records can be stored")
        with self._lock:
            if self.root is None and self._roots.setdefault(build.bundle_ref, build.root) != build.root:
                raise DependencyStoreError("quarantine build reference is already bound")
            self._put(_BUILD, build.evidence())
            return build

    def get_build_evidence(self, bundle_ref: str) -> BuildEvidence:
        return self._get(_BUILD, bundle_ref)

    def get_quarantine_build(self, bundle_ref: str, *, root: Path | str) -> QuarantineBuild:
        evidence = self.get_build_evidence(bundle_ref)
        try:
            return QuarantineBuild(root=Path(root), **_plain(evidence))
        except (OSError, TypeError, ValueError) as error:
            raise DependencyStoreError("quarantine build is missing or corrupt") from error

    def put_supply_chain_report(self, report: SupplyChainReport) -> SupplyChainReport:
        return self._put(_REPORT, report)

    def get_supply_chain_report(self, report_ref: str) -> SupplyChainReport:
        return self._get(_REPORT, report_ref)

    def put_supply_chain_attestation(self, attestation: SupplyChainAttestation) -> SupplyChainAttestation:
        _ATTESTATION.check(attestation)
        with self._lock:
            build = self.get_build_evidence(attestation.bundle_ref)
            if not attestation.matches(build):
                raise DependencyStoreError("supply-chain attestation is not bound to a quarantine build")
            for report_ref in (attestation.license_report_ref, attestation.vulnerability_report_ref):
                if report_ref is not None:
                    self.get_supply_chain_report(report_ref)
            return self._put(_ATTESTATION, attestation)

    def get_supply_chain_attestation(self, bundle_ref: str) -> SupplyChainAttestation:
        return self._get(_ATTESTATION, bundle_ref)

    def put_supply_chain_verification(
        self, verification: SupplyChainVerification, *, bundle_ref: str | None = None,
    ) -> SupplyChainVerification:
        _VERIFICATION.check(verification)
        with self._lock:
            try:
                attestation = (
                    self.get_supply_chain_attestation_by_reference(verification.attestation_ref)
                    if bundle_ref is None else self.get_supply_chain_attestation(bundle_ref)
                )
            except DependencyStoreError as error:
                raise DependencyStoreError("supply-chain verification requires a persisted attestation") from error
            build = self.get_build_evidence(attestation.bundle_ref)
            if not verification.matches(attestation, build):
                raise DependencyStoreError("supply-chain verification authority or build is mismatched")
            return self._put(_VERIFICATION, verification)

    def get_supply_chain_verification(self, attestation_ref: str) -> SupplyChainVerification:
        return self._get(_VERIFICATION, attestation_ref)

    def get_supply_chain_attestation_by_reference(self, attestation_ref: str) -> SupplyChainAttestation:
        attestation_ref = _digest(attestation_ref, "attestation_ref")
        with self._lock:
            if self.root is None:
                references = (ref for spec, ref in self._records if spec == _ATTESTATION)
            else:
                directory = self._open_kind_directory(_ATTESTATION.directory, create=False)
                if directory is None:
                    raise DependencyStoreError("supply-chain attestation was not found")
                try:
                    references = (name[:-6] for name in os.listdir(directory) if name.endswith(".jsonl"))
                finally:
                    os.close(directory)
            for reference in references:
                try:
                    attestation = self.get_supply_chain_attestation(reference)
                except ValueError:
                    continue
                if attestation.content_digest == attestation_ref:
                    return attestation
            raise DependencyStoreError("supply-chain attestation was not found")

    @staticmethod
    def _new_transition(
        history: list[BundleAdmission], admission: BundleAdmission, expected: tuple[BundleAdmission, ...] | None,
    ) -> bool:
        if history and history[-1] == admission and (expected is None or tuple(history[:-1]) == expected):
            return False
        if expected is not None and tuple(history) != expected:
            raise DependencyStoreError("dependency admission changed during review")
        try:
            BundleAdmissionController().restore([*history, admission])
        except AdmissionError as error:
            raise DependencyStoreError("invalid dependency admission transition") from error
        return True

    def append_admission(
        self, admission: BundleAdmission, expected: tuple[BundleAdmission, ...] | None = None,
    ) -> BundleAdmission:
        _ADMISSION.check(admission)
        with self._lock:
            if self.root is None:
                history = self._admissions.setdefault(admission.bundle_ref, [])
                if self._new_transition(history, admission, expected):
                    history.append(admission)
            else:
                self._append_transition(admission, expected)
            return admission

    def admission_history(self, bundle_ref: str) -> tuple[BundleAdmission, ...]:
        bundle_ref = _digest(bundle_ref, "bundle_ref")
        with self._lock:
            if self.root is None:
                return tuple(self._admissions.get(bundle_ref, ()))
            try:
                records = self._read_records(_ADMISSION.directory, bundle_ref)
                return tuple(_ADMISSION.decode(item, bundle_ref) for item in records)
            except (OSError, ValueError) as error:
                raise DependencyStoreError("dependency admission history is corrupt") from error

    def _read_records(self, kind: str, reference: str) -> list[dict[str, Any]]:
        directory = self._open_kind_directory(kind, create=False)
        if directory is None:
            return []
        try:
            filename = self._record_filename(reference)
            flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
            try:
                descriptor = os.open(filename, flags, dir_fd=directory)
            except FileNotFoundError:
                return []
            try:
                if kind == _ADMISSION.directory:
                    fcntl.flock(descriptor, fcntl.LOCK_SH)
                return self._decode_jsonl(self._read_descriptor(descriptor), append=kind == _ADMISSION.directory)
            finally:
                os.close(descriptor)
        finally:
            os.close(directory)

    def _read_single(self, kind: str, reference: str, *, optional: bool = False) -> dict[str, Any] | None:
        records = self._read_records(kind, reference)
        if optional and not records:
            return None
        if len(records) != 1:
            raise DependencyStoreError("immutable dependency record must have one JSONL entry")
        return records[0]

    def _put_once(
        self,
        kind: str,
        reference: str,
        record: dict[str, Any],
    ) -> None:
        directory = self._open_kind_directory(kind, create=True)
        assert directory is not None
        try:
            filename = self._record_filename(reference)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                descriptor = os.open(filename, flags, 0o600, dir_fd=directory)
            except FileExistsError:
                existing = self._read_single(kind, reference)
                if existing != record:
                    raise DependencyStoreError("content reference is already bound to different data")
                return
            try:
                self._write_descriptor(descriptor, record)
            finally:
                os.close(descriptor)
        except DependencyStoreError:
            raise
        except OSError as error:
            raise DependencyStoreError("dependency store write failed closed") from error
        finally:
            os.close(directory)

    def _append_transition(
        self, admission: BundleAdmission, expected: tuple[BundleAdmission, ...] | None,
    ) -> None:
        reference = admission.bundle_ref
        directory = self._open_kind_directory(_ADMISSION.directory, create=True)
        assert directory is not None
        descriptor = -1
        try:
            filename = self._record_filename(reference)
            flags = (
                os.O_RDWR | os.O_NONBLOCK
                | os.O_CREAT
                | os.O_APPEND
                | getattr(os, "O_NOFOLLOW", 0)
            )
            descriptor = os.open(filename, flags, 0o600, dir_fd=directory)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            records = self._decode_jsonl(self._read_descriptor(descriptor), append=True)
            history = [_ADMISSION.decode(item, reference) for item in records]
            if self._new_transition(history, admission, expected):
                self._write_descriptor(descriptor, _ADMISSION.encode(admission), append=True)
        except DependencyStoreError:
            raise
        except OSError as error:
            raise DependencyStoreError("dependency store append failed closed") from error
        finally:
            if descriptor != -1:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                finally:
                    os.close(descriptor)
            os.close(directory)

    @staticmethod
    def _record_filename(reference: str) -> str:
        return f"{_digest(reference, 'record_ref')}.jsonl"

    def _open_kind_directory(self, kind: str, *, create: bool) -> int | None:
        if self.root is None:
            raise DependencyStoreError("persistent path is unavailable")
        if kind not in _KINDS:
            raise DependencyStoreError("unsupported dependency store record kind")
        kind_path = self.root / kind
        self._assert_no_symlink_ancestors(kind_path)
        if create:
            kind_path.mkdir(parents=True, exist_ok=True)
        elif not kind_path.exists():
            return None
        if kind_path.is_symlink() or not kind_path.is_dir():
            raise DependencyStoreError("dependency store record directory is not safe")
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            return os.open(kind_path, flags)
        except OSError as error:
            raise DependencyStoreError("dependency store record directory is unavailable") from error

    @staticmethod
    def _read_descriptor(descriptor: int) -> bytes:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise DependencyStoreError("dependency evidence must be a regular file with one link")
        os.lseek(descriptor, 0, os.SEEK_SET)
        chunks: list[bytes] = []
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)

    @staticmethod
    def _write_descriptor(
        descriptor: int,
        record: dict[str, Any],
        *,
        append: bool = False,
    ) -> None:
        if not append:
            os.lseek(descriptor, 0, os.SEEK_SET)
        payload = (json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        os.fsync(descriptor)

    @staticmethod
    def _decode_jsonl(raw: bytes, *, append: bool = False) -> list[dict[str, Any]]:
        try:
            return parse_jsonl(raw, strict=True, require_terminator=append)
        except (RecursionError, ValueError) as error:
            raise DependencyStoreError("dependency store contains invalid JSONL") from error

    @staticmethod
    def _assert_no_symlink_ancestors(path: Path) -> None:
        current = path
        while True:
            if current.is_symlink():
                raise DependencyStoreError("dependency store path cannot contain a symlink")
            if current.parent == current:
                return
            current = current.parent


__all__ = ["DependencyStore", "DependencyStoreError"]
