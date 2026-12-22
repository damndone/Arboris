"""Durable JSONL entries and immutable indexes shared by session readers."""

from __future__ import annotations

import hashlib
import json
import os
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any

from ..canonical import load_request_json
from ..jsonl_store import append_bytes, journal_directory, journal_file, journal_generation, journal_version
from ..native_research_runtime import interrupted_event


class SessionAppendConflict(ValueError):
    """An append-once identity conflicts with content or the current branch."""


class SessionAppendPendingError(ValueError):
    """A pending append intent must be explicitly verified before proceeding."""


def append_identity(key: str, stage: str, digest: str) -> dict[str, str]:
    if any(not isinstance(value, str) or not value.strip() or len(value) > 512
           for value in (key, stage)):
        raise ValueError("append-once key and stage must be bounded non-empty strings")
    if not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise ValueError("append-once payload digest is invalid")
    return {"key": key, "stage": stage, "payload_sha256": digest}


def decode_append_identity(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != {"key", "stage", "payload_sha256"}:
        raise ValueError("append-once identity metadata is invalid")
    return append_identity(value["key"], value["stage"], value["payload_sha256"])


def validate_session_json(value: Any, owner: str) -> None:
    """Check shapes without encoding a subtree at each level. The encoder rejects nonfinite floats."""
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError(f"{owner} requires string JSON keys")
            validate_session_json(item, owner)
    elif type(value) is list:
        for item in value:
            validate_session_json(item, owner)
    elif value is not None and type(value) not in {str, int, float, bool}:
        raise ValueError(f"{owner} must contain JSON values")


def session_payload_digest(entry_type: str, payload: dict[str, Any]) -> str:
    if not isinstance(entry_type, str) or not entry_type or type(payload) is not dict:
        raise ValueError("append-once requires an entry type and JSON payload object")
    validate_session_json(payload, "append-once payload")
    encoded = json.dumps({"entry_type": entry_type, "payload": payload}, ensure_ascii=False,
                         sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class EntryRef:
    session_id: str
    entry_id: str

    def to_dict(self) -> dict[str, str]:
        return {"session_id": self.session_id, "entry_id": self.entry_id}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "EntryRef":
        return cls(session_id=str(value["session_id"]), entry_id=str(value["entry_id"]))


@dataclass(frozen=True)
class SessionTreeEntry:
    entry_id: str
    session_id: str
    entry_type: str
    payload: dict[str, Any]
    parent_ref: EntryRef | None
    created_at: str
    schema_version: str = "agent.session_entry.v1"
    idempotency: dict[str, str] | None = None

    def payload_digest(self):
        return session_payload_digest(self.entry_type, self.payload)

    def to_dict(self) -> dict[str, Any]:
        value = {
            "schema_version": self.schema_version,
            "entry_id": self.entry_id,
            "session_id": self.session_id,
            "entry_type": self.entry_type,
            "payload": self.payload,
            "parent_ref": self.parent_ref.to_dict() if self.parent_ref else None,
            "created_at": self.created_at,
        }
        if self.idempotency is not None:
            value["idempotency"] = dict(self.idempotency)
        return value

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "SessionTreeEntry":
        parent = value.get("parent_ref")
        return cls(
            entry_id=str(value["entry_id"]),
            session_id=str(value["session_id"]),
            entry_type=str(value["entry_type"]),
            payload=dict(value.get("payload") or {}),
            parent_ref=EntryRef.from_dict(parent) if parent else None,
            created_at=str(value["created_at"]),
            schema_version=str(value.get("schema_version", "agent.session_entry.v1")),
            idempotency=decode_append_identity(value["idempotency"]) if value.get("idempotency") is not None else None,
        )


@dataclass(frozen=True)
class _EntryHeader:
    """Validated immutable envelope facts; no parsed payload is retained."""

    entry_id: str
    session_id: str
    entry_type: str
    parent_ref: EntryRef | None
    created_at: str
    schema_version: str
    idempotency: tuple[str, str, str] | None

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "_EntryHeader":
        entry = SessionTreeEntry.from_dict(value)
        identity = entry.idempotency
        return cls(entry.entry_id, entry.session_id, entry.entry_type, entry.parent_ref,
                   entry.created_at, entry.schema_version,
                   (identity["key"], identity["stage"], identity["payload_sha256"]) if identity else None)

    def to_entry(self) -> SessionTreeEntry:
        identity = self.idempotency
        return SessionTreeEntry(entry_id=self.entry_id, session_id=self.session_id,
            entry_type=self.entry_type, payload={}, parent_ref=self.parent_ref,
            created_at=self.created_at, schema_version=self.schema_version,
            idempotency={"key": identity[0], "stage": identity[1], "payload_sha256": identity[2]}
                if identity else None)


@dataclass
class LogIndex:
    """One version of a session log: its lines and where each entry is.

    Payloads are not kept parsed: every reader still gets objects of its own,
    so a caller that changes what it was given cannot change another's view.
    """

    offsets: list[tuple[bytes, int, int]]
    by_id: dict[str, list[int]]
    by_key: dict[tuple[str, str], list[int]]
    meta: list[tuple[str, dict[str, Any] | None, str | None]]
    receipts: dict[str, list[int]]
    strict: bool = True
    headers: list[dict | _EntryHeader | None] = field(default_factory=list)
    confirmations: dict[int, tuple[str, str]] = field(default_factory=dict)
    checkpoints: dict[int, str] = field(default_factory=dict)
    person: set[int] = field(default_factory=set)
    checked: int = 0

    def header(self, position):
        with _LOG_INDEX_LOCK:
            header = self.headers[position]
            if isinstance(header, dict):
                header = _EntryHeader.from_dict(header)
                self.headers[position] = header
        return header

    def verify_headers(self):
        if not self.strict:
            raise ValueError("Verify every session record before using a durable receipt")
        for position in range(self.checked, len(self.offsets)):
            self.header(position)
            self.checked = position + 1

    def position(self, ref, *, unique, first=False):
        found = self.by_id.get(ref.entry_id)
        if not found:
            raise KeyError(f"unknown session entry: {ref.session_id}/{ref.entry_id}")
        pos = found[0 if first else -1]
        if unique:
            header = self.header(pos) or entry_at(self, pos)
            if len(found) != 1 or header.session_id != ref.session_id:
                raise ValueError("Research inputs require a unique entry in the referenced session.")
        return pos

    def line(self, position: int) -> str:
        data, start, end = self.offsets[position]
        return str(memoryview(data)[start:end], "utf-8").removesuffix("\r")

    def extended(self):
        return LogIndex(self.offsets.copy(), self.by_id.copy(), self.by_key.copy(),
                         self.meta.copy(), self.receipts.copy(), self.strict,
                         self.headers.copy(), self.confirmations.copy(), self.checkpoints.copy(),
                         self.person.copy(), self.checked)


@dataclass
class _CachedLog:
    generation: tuple[int, ...]
    index: LogIndex
    pending: list[bytes] = field(default_factory=list)


_LOG_INDEXES: OrderedDict[str, _CachedLog] = OrderedDict()
_LOG_INDEX_LOCK = Lock()
_LOG_INDEX_LIMIT = 32
_LOG_BYTES_LIMIT = 64 * 1024 * 1024


def _retain(key, cached):
    _LOG_INDEXES[key] = cached
    _LOG_INDEXES.move_to_end(key)
    size = sum(item.generation[2] for item in _LOG_INDEXES.values())
    while len(_LOG_INDEXES) > _LOG_INDEX_LIMIT or size > _LOG_BYTES_LIMIT:
        size -= _LOG_INDEXES.popitem(last=False)[1].generation[2]


def _remember_append(path, before, after, line):
    if after[2] != before[2] + len(line):
        return
    key = str(path.absolute())
    with _LOG_INDEX_LOCK:
        cached = _LOG_INDEXES.get(key)
        if not before[2]:
            cached = _CachedLog(before, LogIndex([], {}, {}, [], {}))
        if cached is not None and cached.generation == before:
            cached.pending.append(line)
            cached.generation = after
            _retain(key, cached)


def _add_position(table, key, position):
    table[key] = [*table.get(key, ()), position]


def _index_line(index: LogIndex, data: bytes, start: int, end: int) -> None:
    position = len(index.offsets)
    index.offsets.append((data, start, end))
    line = index.line(position)
    if not line.strip():
        index.offsets.pop()
        return
    try:
        value = load_request_json(line)
    except ValueError:
        index.strict = False
        value = json.loads(line)
    if not isinstance(value, dict) or "entry_id" not in value or "entry_type" not in value:
        raise ValueError("Invalid session log entry")
    entry_id = str(value["entry_id"])
    _add_position(index.by_id, entry_id, position)
    identity = value.get("idempotency")
    if identity is not None:
        _add_position(index.by_key, (str(identity["key"]), str(identity["stage"])), position)
    index.meta.append((str(value["entry_type"]), value.get("parent_ref"),
                       str(identity["key"]) if identity is not None else None))
    payload = _session_payload(value)
    header = {k: value[k] for k in (
        "entry_id", "session_id", "entry_type", "parent_ref", "created_at", "schema_version", "idempotency")
        if k in value} if isinstance(payload, dict) else None
    index.headers.append(header)
    if header is None:
        index.strict = False
        return
    if value["entry_type"] == "turn_state":
        index.checkpoints[position] = payload.get("command_id")
    elif value["entry_type"] == "message" and payload.get("role") == "user":
        index.person.add(position)
    elif value["entry_type"] == "tool_receipt":
        _add_position(index.receipts, str(payload.get("invocation_id")), position)
    elif (value["entry_type"] == "custom_message"
          and payload.get("message_type") == "operation_confirmation"
          and isinstance(review := payload.get("confirmation"), dict)
          and review.get("session_id") == value.get("session_id")
          and isinstance(review.get("proposal_id"), str) and isinstance(review.get("operation_id"), str)):
        index.confirmations[position] = review["operation_id"], review["proposal_id"]


def log_index(path: Path) -> LogIndex:
    """Reuse only exact generations and the bytes our locked writer published."""
    key = str(path.absolute())
    try:
        for _ in range(4):
            current = journal_version(path)
            with _LOG_INDEX_LOCK:
                cached = _LOG_INDEXES.get(key)
                seen = cached.generation if cached else None
                if cached is not None and seen == current:
                    _LOG_INDEXES.move_to_end(key)
                    if not cached.pending:
                        return cached.index
                    index = cached.index.extended()
                    lines = tuple(cached.pending)
                else:
                    index = None
            if index is None:
                with journal_file(path) as stream:
                    if current != journal_generation(os.fstat(stream.fileno())):
                        continue
                    data = stream.read()
                    if current != journal_generation(os.fstat(stream.fileno())):
                        continue
                if current != journal_version(path):
                    continue
                index = LogIndex([], {}, {}, [], {})
                _index_contents(index, data)
                if data and not data.endswith(b"\n"):
                    return index
            else:
                for line in lines:
                    _index_line(index, line, 0, len(line) - 1)
            with _LOG_INDEX_LOCK:
                if _LOG_INDEXES.get(key) is cached and (cached is None or cached.generation == seen):
                    _retain(key, _CachedLog(current, index))
            return index
    except FileNotFoundError as exc:
        raise KeyError(f"unknown session: {path.stem}") from exc
    raise SessionAppendPendingError("Session changed repeatedly during load. Retry after the current write.")


def _index_contents(index, data):
    start = 0
    while start < len(data):
        end = data.find(b"\n", start)
        if end < 0:
            if not _complete_tail(data[start:]):
                break
            end = len(data)
        _index_line(index, data, start, end)
        start = end + 1


def _session_payload(value):
    payload = value.get("payload")
    if payload is None and value.get("entry_type") == "message":
        return {}
    return payload


def _complete_tail(tail):
    if not tail.strip():
        return True
    try:
        row = load_request_json(tail.decode("utf-8"))
    except UnicodeDecodeError as exc:
        if exc.end == len(tail) and exc.reason == "unexpected end of data" and interrupted_event(tail[:exc.start] + b"x"):
            return False
        raise ValueError("Invalid session encoding. Preserve the log for recovery.") from exc
    except json.JSONDecodeError as exc:
        if interrupted_event(tail):
            return False
        raise ValueError("Invalid session tail. Preserve the log for recovery.") from exc
    try:
        if not isinstance(row, dict) or not isinstance(_session_payload(row), dict):
            raise ValueError
        SessionTreeEntry.from_dict(row)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid session entry. Preserve the log for recovery.") from exc
    return True


def _end_with_complete_line(descriptor: int) -> None:
    """Before an append: drop a torn last line, or terminate a complete one."""
    size = os.fstat(descriptor).st_size
    if os.pread(descriptor, 1, size - 1) == b"\n":
        return
    start = size
    while start > 0:
        step = min(65536, start)
        chunk = os.pread(descriptor, step, start - step)
        newline = chunk.rfind(b"\n")
        if newline >= 0:
            start = start - step + newline + 1
            break
        start -= step
    tail = os.pread(descriptor, size - start, start)
    if _complete_tail(tail):
        append_bytes(descriptor, b"\n")
    else:
        os.ftruncate(descriptor, start)
    os.fsync(descriptor)


def entry_at(index: LogIndex, position: int) -> "SessionTreeEntry":
    return SessionTreeEntry.from_dict(json.loads(index.line(position)))


def forget_session_log(path):
    with _LOG_INDEX_LOCK:
        _LOG_INDEXES.pop(str(path.absolute()), None)


def append_line(path: Path, value: dict[str, Any]) -> None:
    """Make one complete line durable at the end of the log; the caller holds the file lock.

    The session creator publishes a private empty file. Only a proven incomplete
    last object can be repaired. Readers keep immutable snapshots across writes.
    """
    line = (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    with journal_file(path, mode="r+b") as stream:
        descriptor = stream.fileno()
        before = journal_generation(os.fstat(descriptor))
        if before != journal_version(path):
            raise SessionAppendPendingError("Session changed before append")
        if before[2]:
            _end_with_complete_line(descriptor)
        else:
            os.fchmod(descriptor, 0o600)
        append_bytes(descriptor, line)
        os.fsync(descriptor)
        after = journal_generation(os.fstat(descriptor))
        if after != journal_version(path):
            raise SessionAppendPendingError("Session changed during append. Check the committed entry before retrying.")
        if not before[2]:
            with journal_directory(path.parent) as folder:
                os.fsync(folder)
        _remember_append(path, before, after, line)
