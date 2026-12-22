"""Descriptor-bound append-only store for official domain-memory control records."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
import fcntl
import json
import os
from threading import RLock
from typing import Iterator

from .contracts import (
    DomainMemoryApprovalRecord,
    DomainMemoryContentRevision,
    DomainMemoryContractError,
    DomainMemoryValidityRecord,
)
from .scope import MemoryScope
from .source_access import SourceAccessBinding, SourceAccessValidityRecord
from ..canonical import load_request_json
from ..jsonl_store import journal_generation
from ..native_research_runtime import append_locked


class DomainMemoryStoreError(DomainMemoryContractError):
    """The official memory store cannot be safely read or written."""


class DomainMemoryStoreConflict(DomainMemoryStoreError):
    """An append-only identity, CAS, or lifecycle transition was violated."""


_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


@contextmanager
def _opened(name, flags, directory=None):
    fd = os.open(name, flags | _O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
    try:
        yield fd
    finally:
        os.close(fd)


class RecordJournal:
    """A descriptor-bound history. Each owner declares its wire types, byte limit and error type."""

    key = "record"
    limit = 4 * 1024 * 1024
    name: str
    error: type[ValueError]
    records: dict[str, type]

    def __init__(self, root: Path | str, *, create: bool = True) -> None:
        if not _O_DIRECTORY or not _O_NOFOLLOW:
            raise self.error("safe directory descriptors are unavailable")
        self.root = Path(root).expanduser()
        if not self.root.is_absolute():
            raise self.error("store root must be absolute")
        if not self.root.exists():
            if not create:
                raise self.error("store root is unavailable")
            self.root.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise self.error("store root must be a real directory")
        self.journal_path = self.root / f"{self.name}.jsonl"
        self._lock = RLock()

    @contextmanager
    def _locked_directory(self) -> Iterator[int]:
        lock_name = f".{self.name}.lock"
        try:
            with self._lock, _opened(self.root, os.O_RDONLY | _O_DIRECTORY) as directory, _opened(
                lock_name, os.O_RDWR | os.O_CREAT, directory
            ) as lock:
                journal_generation(os.fstat(lock))
                fcntl.flock(lock, fcntl.LOCK_EX)
                if journal_generation(os.fstat(lock)) != journal_generation(os.stat(lock_name, dir_fd=directory, follow_symlinks=False)):
                    raise self.error("store lock changed")
                if not os.path.samestat(self.root.lstat(), os.fstat(directory)):
                    raise self.error("store root changed")
                yield directory
        except (OSError, ValueError) as exc:
            if isinstance(exc, ValueError) and type(exc) is not ValueError:
                raise
            raise self.error(f"{self.name} lock or I/O failed") from exc

    def _events(self, directory):
        try:
            os.stat(self.journal_path.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            self._generation = None
            return
        with _opened(self.journal_path.name, os.O_RDONLY, directory) as fd:
            generation = journal_generation(os.fstat(fd))
            if generation[2] > self.limit:
                raise self.error("journal is too large")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                for offset, row in enumerate(stream, 1):
                    try:
                        if not row.endswith(b"\n"):
                            raise ValueError("truncated journal")
                        event = load_request_json(row.decode("utf-8"))
                        if not isinstance(event, dict) or event.keys() != {"record_type", self.key}:
                            raise ValueError("invalid journal fields")
                        kind = event["record_type"]
                        record = self.records[kind].from_dict(event[self.key])
                        if hasattr(record, "scope") and not record.scope.exact_match(self.scope):
                            raise ValueError("journal scope mismatch")
                    except (ValueError, KeyError, TypeError, RecursionError) as exc:
                        raise self.error(f"{self.name} journal line {offset} is invalid") from exc
                    yield kind, record
            if generation != journal_generation(self.journal_path.lstat()):
                raise self.error("journal changed during read")
            self._generation = generation

    def _read_locked(self, directory):
        return [item for _, item in self._events(directory)]

    def _read(self):
        with self._locked_directory() as directory:
            return self._read_locked(directory)

    def _append_locked(self, directory, record):
        self._publish_locked(directory, [(next(iter(self.records)), record)])

    def _publish_locked(self, directory, events):
        raw = b"\n".join(
            json.dumps({"record_type": kind, self.key: item.to_dict()}, ensure_ascii=False,
                       sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            for kind, item in events
        )
        flags = os.O_RDWR | os.O_APPEND
        if self._generation is None:
            flags |= os.O_CREAT | os.O_EXCL
        with _opened(self.journal_path.name, flags, directory) as fd:
            current = journal_generation(os.fstat(fd))
            if self._generation is not None and current != self._generation:
                raise self.error("journal changed before append")
            append_locked(fd, self.journal_path, current[2], self.limit, raw)
            self._generation = journal_generation(os.fstat(fd))
            if journal_generation(self.journal_path.lstat()) != self._generation:
                raise self.error("journal changed during append")
        os.fsync(directory)


class ScopedJournal(RecordJournal):
    def __init__(self, root: Path | str, scope: MemoryScope, *, create: bool = True) -> None:
        if not isinstance(scope, MemoryScope):
            raise self.error("store scope is required")
        self.scope = scope
        super().__init__(root, create=create)


class ReviewJournal(ScopedJournal):
    identity: str
    transitions: dict
    initial: set
    conflict: type[ValueError]

    def _advance(self, latest, record):
        key = getattr(record, self.identity)
        current = latest.get(key)
        if current is None:
            if record.revision != 1 or record.status not in self.initial:
                raise self.conflict(f"{self.key} stream must start pending")
        elif (record.revision != current.revision + 1 or record.status not in self.transitions.get(current.status, ())
              or replace(current, revision=record.revision, status=record.status) != record):
            raise self.conflict(f"{self.key} revision was reused or transition is invalid")
        latest[key] = record

    def _read_locked(self, directory):
        latest = {}
        for _, record in self._events(directory):
            self._advance(latest, record)
        return latest

    @contextmanager
    def review(self):
        with self._locked_directory() as directory:
            latest = self._read_locked(directory)

            def append(record):
                if not isinstance(record, next(iter(self.records.values()))) or not record.scope.exact_match(self.scope):
                    raise self.error(f"{self.key} scope does not match store")
                if latest.get(getattr(record, self.identity)) != record:
                    self._advance(latest, record)
                    self._append_locked(directory, record)
                return record

            yield latest, append

    def append(self, record):
        with self.review() as (_, append):
            return append(record)

    def _transition(self, key, expected_revision, status):
        with self.review() as (latest, append):
            current = latest[key]
            if type(expected_revision) is not int or current.revision != expected_revision:
                raise self.conflict(f"{self.key} revision is stale")
            return append(replace(current, revision=current.revision + 1, status=status))


class MemorySnapshot:
    """One consistent set of approvals, content revisions and source access decisions."""

    def __init__(self):
        self.contents = {}
        self.latest = {}
        self.bindings = {}
        self.sources = {}
        self.grants = {}
        self.restorations = set()
        self.approvals = {}
        self.validity = {}

    def content(self, item):
        current = self.latest.get(item.memory_id)
        if current and current.revision == item.revision:
            if current.content_hash != item.content_hash:
                raise DomainMemoryStoreConflict("content revision is bound to another hash")
            return current
        if item.revision != (current.revision + 1 if current else 1) or item.supersedes_revision != (current.revision if current else None):
            raise DomainMemoryStoreConflict("content revisions must be contiguous and superseding")
        self.contents[item.memory_id, item.revision] = self.latest[item.memory_id] = item

    def binding(self, item):
        current = self.bindings.get(item.binding_ref)
        if current and current != item:
            raise DomainMemoryStoreConflict("source binding identity was reused")
        self.bindings[item.binding_ref] = item
        return current

    def source_validity(self, item):
        binding = self.bindings.get(item.binding_ref)
        if binding is None:
            raise DomainMemoryStoreConflict("source validity references an unknown binding")
        if binding.source_tombstone_ref is not None and item.state == "valid":
            raise DomainMemoryStoreConflict("a tombstoned source cannot become valid")
        current = self.sources.get(item.binding_ref)
        if current:
            if current == item:
                return current
            if item.validity_revision != current.validity_revision + 1 or item.control_sequence <= current.control_sequence:
                raise DomainMemoryStoreConflict("source validity revisions must be contiguous and monotonic")
            if current.state != "valid" or item.state == "valid":
                raise DomainMemoryStoreConflict("source access cannot be silently restored")
        elif (item.validity_revision, item.control_sequence, item.state) != (1, 1, "valid"):
            raise DomainMemoryStoreConflict("source access must begin with a valid grant")
        self.sources[item.binding_ref] = item

    def approve(self, item):
        content = self.contents.get((item.memory_id, item.content_revision))
        if content is None or content.content_hash != item.content_hash or not content.scope.exact_match(item.scope):
            raise DomainMemoryStoreConflict("approval is not bound to the exact content revision")
        existing = self.grants.get(item.approval_ref)
        if existing:
            if existing != item:
                raise DomainMemoryStoreConflict("approval identity was reused")
            return existing
        current = self.approvals.get(item.memory_id)
        expected = current.approval_ref if current else None
        sequence = current.grant_control_sequence + 1 if current else 1
        if (item.expected_current_approval_ref, item.supersedes_approval_ref, item.grant_control_sequence) != (expected, expected, sequence):
            raise DomainMemoryStoreConflict("approval CAS or grant sequence failed")
        self.grants[item.approval_ref] = self.approvals[item.memory_id] = item

    def update_validity(self, item):
        approval = self.grants.get(item.approval_ref)
        if approval is None or approval.memory_id != item.memory_id or approval.content_revision != item.content_revision:
            raise DomainMemoryStoreConflict("validity is not bound to its approval")
        if item.control_sequence != approval.grant_control_sequence:
            raise DomainMemoryStoreConflict("validity control sequence does not match approval")
        current = self.validity.get(item.approval_ref)
        if current == item:
            return current
        if item.validity_revision != (current.validity_revision + 1 if current else 1):
            raise DomainMemoryStoreConflict("validity revisions must be contiguous")
        if current and (current.state != "active" or item.state == "active"):
            raise DomainMemoryStoreConflict("validity cannot be restored in place")
        if item.state == "active" and self.approvals.get(item.memory_id) != approval:
            raise DomainMemoryStoreConflict("only the current approval may become active")
        if item.state == "active" and approval.supersedes_approval_ref:
            self.restorations.update((item.memory_id, ref) for ref in item.evidence_refs)
        self.validity[item.approval_ref] = item

    def latest_validity(self, memory_id):
        grant = self.approvals.get(memory_id)
        return self.validity.get(grant.approval_ref) if grant else None

    def current_validity(self, memory_id):
        latest = self.latest_validity(memory_id)
        return latest if latest and latest.state == "active" else None

    def approved_contents(self, *, active_only=False):
        return tuple(self.contents[key, self.approvals[key].content_revision] for key in sorted(self.approvals)
                     if not active_only or self.current_validity(key))


class DomainMemoryStore(ScopedJournal):
    """A single explicit scope's content, access, approval, and validity journal."""

    name = "domain-memory"
    limit = 16 * 1024 * 1024
    error = DomainMemoryStoreError
    _handlers = {
        "memory_content": (DomainMemoryContentRevision, MemorySnapshot.content),
        "source_access_binding": (SourceAccessBinding, MemorySnapshot.binding),
        "source_access_validity": (SourceAccessValidityRecord, MemorySnapshot.source_validity),
        "memory_approval": (DomainMemoryApprovalRecord, MemorySnapshot.approve),
        "memory_validity": (DomainMemoryValidityRecord, MemorySnapshot.update_validity),
    }
    records = {kind: model for kind, (model, _) in _handlers.items()}

    def _read_locked(self, directory):
        snapshot = MemorySnapshot()
        for kind, item in self._events(directory):
            self._handlers[kind][1](snapshot, item)
        return snapshot

    @contextmanager
    def transaction(self):
        with self._locked_directory() as directory:
            snapshot = self._read_locked(directory)

            def append(*events):
                pending = []
                for kind, item in events:
                    if not isinstance(item, self.records[kind]) or hasattr(item, "scope") and not item.scope.exact_match(self.scope):
                        raise DomainMemoryStoreError(f"{kind} type or scope does not match the store")
                    existing = self._handlers[kind][1](snapshot, item)
                    if existing is None:
                        pending.append((kind, item))
                if pending:
                    self._publish_locked(directory, pending)
                if len(events) == 1:
                    return existing if existing is not None else item

            yield snapshot, append

    def _append(self, kind, item):
        with self.transaction() as (_, append):
            return append((kind, item))

    def append_content(self, content: DomainMemoryContentRevision) -> DomainMemoryContentRevision:
        return self._append("memory_content", content)

    def append_binding(self, binding: SourceAccessBinding) -> SourceAccessBinding:
        return self._append("source_access_binding", binding)

    def append_source_validity(self, validity: SourceAccessValidityRecord) -> SourceAccessValidityRecord:
        return self._append("source_access_validity", validity)

    def append_approval(self, approval: DomainMemoryApprovalRecord) -> DomainMemoryApprovalRecord:
        return self._append("memory_approval", approval)

    def append_validity(self, validity: DomainMemoryValidityRecord) -> DomainMemoryValidityRecord:
        return self._append("memory_validity", validity)

    def snapshot(self) -> MemorySnapshot:
        return self._read()

    def get_content(self, memory_id: str, revision: int) -> DomainMemoryContentRevision:
        return self.snapshot().contents[memory_id, revision]

    def list_content(self) -> tuple[DomainMemoryContentRevision, ...]:
        return tuple(self.snapshot().contents.values())

    def list_bindings(self) -> tuple[SourceAccessBinding, ...]:
        return tuple(self.snapshot().bindings.values())

    def current_source_validity(self, binding_ref: str) -> SourceAccessValidityRecord | None:
        return self.snapshot().sources.get(binding_ref)

    def current_approval(self, memory_id: str) -> DomainMemoryApprovalRecord | None:
        return self.snapshot().approvals.get(memory_id)

    def current_validity(self, memory_id: str) -> DomainMemoryValidityRecord | None:
        return self.snapshot().current_validity(memory_id)

    def latest_validity(self, memory_id: str) -> DomainMemoryValidityRecord | None:
        return self.snapshot().latest_validity(memory_id)

    def active_contents(self) -> tuple[DomainMemoryContentRevision, ...]:
        return self.snapshot().approved_contents(active_only=True)


__all__ = ["DomainMemoryStore", "DomainMemoryStoreConflict", "DomainMemoryStoreError"]
