"""Durable, replayable events emitted by an AgentCore run."""

from __future__ import annotations

import json
import os
from bisect import bisect_right
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, RLock
from typing import Any
from uuid import uuid4

from ..canonical import load_request_json
from ..jsonl_store import confirmed_log_removal, journal_directory, journal_file, journal_generation, journal_version
from ..native_research_runtime import interrupted_event, journal


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class AgentEvent:
    event_id: str
    session_id: str
    seq: int
    event_type: str
    payload: dict[str, Any]
    command_id: str | None
    created_at: str
    schema_version: str = "agent.event.v1"

    def matches(self, event_type, payload, command_id):
        from ..research_contracts import same_request
        return (self.event_type == event_type and self.command_id == command_id
                and same_request(self.payload, payload))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "event_id": self.event_id,
            "session_id": self.session_id,
            "seq": self.seq,
            "event_type": self.event_type,
            "payload": self.payload,
            "command_id": self.command_id,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AgentEvent":
        return cls(
            event_id=str(value["event_id"]),
            session_id=str(value["session_id"]),
            seq=int(value["seq"]),
            event_type=str(value["event_type"]),
            payload=dict(value.get("payload") or {}),
            command_id=value.get("command_id"),
            created_at=str(value["created_at"]),
            schema_version=str(value.get("schema_version", "agent.event.v1")),
        )


_INDEXES = OrderedDict()
_INDEX_LOCK = Lock()
_INDEX_LIMIT = 32
_INDEX_BYTES = 32 << 20


def _take_index(path):
    with _INDEX_LOCK:
        return _INDEXES.pop(path, None)


def _retain_index(path, tail):
    with _INDEX_LOCK:
        if path in _INDEXES or not tail.size:
            return
        _INDEXES[path] = tail
        size = sum(index.size for index in _INDEXES.values())
        while len(_INDEXES) > _INDEX_LIMIT or size > _INDEX_BYTES:
            size -= _INDEXES.popitem(last=False)[1].size


class AgentEventStream:
    """A per-session JSONL event stream with idempotent event emission."""

    def __init__(self, root: Path | str, *, create: bool = True) -> None:
        self.root = Path(root)
        self.events_dir = self.root.absolute() / "agent-events"
        if create:
            with journal_directory(self.events_dir, create=True):
                pass
        self._lock = RLock()
        self._oversize: tuple[Path, _Tail] | None = None

    def _path(self, session_id: str) -> Path:
        if not session_id or Path(session_id).name != session_id:
            raise ValueError("session_id must be a non-empty path-safe identifier")
        return self.events_dir / f"{session_id}.jsonl"

    def emit(
        self,
        session_id: str,
        event_type: str,
        payload: dict[str, Any],
        *,
        command_id: str | None = None,
        event_id: str | None = None,
    ) -> AgentEvent:
        if not isinstance(event_type, str) or not event_type:
            raise ValueError("event_type must not be empty")
        if event_id is not None and (not isinstance(event_id, str) or not event_id):
            raise ValueError("event_id must be a non-empty string")
        path = self._path(session_id)
        with self._lock, journal(path, events=True) as publish, self._indexed(path, session_id) as (tail, _):
            requested_id = event_id or uuid4().hex
            if requested_id in tail.ids:
                with journal_file(path) as stream:
                    stream.seek(tail.ids[requested_id])
                    prior = _decode(stream.readline(), session_id)
                if prior.event_id != requested_id or not prior.matches(event_type, payload, command_id):
                    raise ValueError("An event identifier cannot be reused for different content")
                return prior
            event = AgentEvent(
                event_id=requested_id,
                session_id=session_id,
                seq=tail.last_seq + 1,
                event_type=event_type,
                payload=dict(payload),
                command_id=command_id,
                created_at=_now(),
            )
            line = json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
            publish(line)
            offset = tail.size + int(tail.separator)
            tail.add(event, offset)
            tail.size = offset + len(line) + 1
            tail.separator = False
            current = journal_version(path)
            if tail.size != current[2]:
                raise ValueError("Event journal changed during publication. Reconcile before retrying.")
            tail.generation = current
            return event

    @contextmanager
    def _indexed(self, path, session_id, after=None):
        """Only one request owns a mutable index. Concurrent readers can rebuild independently."""
        tail, rows = self._load(path, session_id, after)
        yield tail, rows
        if tail.size > _INDEX_BYTES:
            self._oversize = path, tail
        else:
            _retain_index(path, tail)

    def _load(self, path: Path, session_id: str, after: int | None):
        previous, self._oversize = self._oversize, None
        tail = previous[1] if previous and previous[0] == path else _take_index(path)
        try:
            current = journal_version(path)
        except FileNotFoundError:
            return _Tail(), []
        if tail and tail.generation == current and tail.size == current[2]:
            if after is None or after >= tail.last_seq:
                return tail, []
        events = []
        with journal_file(path) as stream:
            current = journal_generation(os.fstat(stream.fileno()))
            size = current[2]
            if tail is None or tail.generation != current or (after is not None and after <= 0):
                tail = _Tail()
            start = tail.size
            if after is not None and tail.seqs and after < tail.last_seq:
                first = bisect_right(tail.seqs, after) if tail.ordered else 0
                start = tail.offsets[first]
            stream.seek(start)
            while start < size:
                raw = stream.readline(size - start)
                if not raw:
                    raise ValueError("Event journal changed during replay")
                indexed = start < tail.size
                if raw.strip():
                    try:
                        event = _decode(raw, session_id)
                    except UnicodeDecodeError as error:
                        if after is None or raw.endswith(b"\n") or error.reason != "unexpected end of data":
                            raise
                        break
                    except json.JSONDecodeError:
                        if not interrupted_event(raw):
                            raise
                    else:
                        if not indexed:
                            tail.index(stream, event, start)
                        if indexed and event.event_id not in tail.ids:
                            raise ValueError("The indexed event history changed. Reopen the session to reconcile it")
                        if after is not None and event.seq > after and start == tail.ids[event.event_id]:
                            events.append(event)
                start += len(raw)
                if not indexed:
                    tail.size = start
                    tail.separator = not raw.endswith(b"\n")
            tail.generation = current
        return tail, events

    @contextmanager
    def confirmed_removal(self, session_id: str):
        path = self._path(session_id)
        with self._lock:
            with confirmed_log_removal(path):
                yield
            self._oversize = None
            _take_index(path)

    def delete(self, session_id: str) -> None:
        """Remove a deleted conversation's event log."""
        with self.confirmed_removal(session_id):
            pass

    def replay(self, session_id: str, *, after_seq: int = 0) -> list[AgentEvent]:
        """An idle poll validates the journal without opening its history. Busy readers seek to the first requested row."""
        path = self._path(session_id)
        with self._lock, self._indexed(path, session_id, after_seq) as (_, rows):
            return rows


def _decode(raw, session):
    value = load_request_json(raw.decode("utf-8"))
    if (not isinstance(value, dict) or value.get("session_id") != session
            or type(value.get("seq")) is not int or value["seq"] < 1
            or not isinstance(value.get("event_id"), str) or not value["event_id"]):
        raise ValueError("Reconcile the event identity and session before replay")
    try:
        return AgentEvent.from_dict(value)
    except (TypeError, KeyError) as exc:
        raise ValueError("Invalid session event") from exc


@dataclass
class _Tail:
    size: int = 0
    last_seq: int = 0
    ids: dict[str, int] = field(default_factory=dict)
    seqs: list[int] = field(default_factory=list)
    offsets: list[int] = field(default_factory=list)
    ordered: bool = True
    generation: tuple[int, ...] = ()
    separator: bool = False

    def index(self, stream, event, offset):
        original = self.ids.get(event.event_id)
        if original is None:
            self.add(event, offset)
            return
        resume = stream.tell()
        stream.seek(original)
        prior = _decode(stream.readline(), event.session_id)
        stream.seek(resume)
        if (prior.seq != event.seq or prior.schema_version != event.schema_version
                or not prior.matches(event.event_type, event.payload, event.command_id)):
            raise ValueError("Reconcile the conflicting entries for this event identifier")

    def add(self, event: AgentEvent, offset: int):
        if self.seqs and event.seq <= self.seqs[-1]:
            self.ordered = False
        self.last_seq = max(self.last_seq, event.seq)
        self.ids[event.event_id] = offset
        self.seqs.append(event.seq)
        self.offsets.append(offset)
