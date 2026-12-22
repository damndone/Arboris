from __future__ import annotations

import os
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .domain import TERMINAL_RUN_STATUSES
from .jsonl_store import journal_file, journal_generation, jsonl_writer, parse_jsonl
from .native_research_runtime import JournalPublishedError


def terminal_status(event):
    status = event.get("status")
    if isinstance(status, str) and status in TERMINAL_RUN_STATUSES and event.get("event") == f"workflow_{status}":
        return status


def run_key(run_id, run_root):
    root = Path(run_root)
    return run_id, root.parent.parent.resolve() / root.parent.name / root.name / "workflow_log.jsonl"


def event_name(event):
    name = event.get("event", "progress")
    if not isinstance(name, str) or not name.isascii() or not name.isidentifier():
        raise ValueError("Invalid workflow event name")
    if name.startswith("workflow_") and not terminal_status(event) and not (
        name == "workflow_cancel_requested" and event.get("status") == "cancelling"
    ):
        raise ValueError("Workflow event does not match its status")
    return name


def progress_event(run_id, sequence, fields):
    event_name(fields)
    return {"step": None, "message": "", "status": None, "timestamp": datetime.now(timezone.utc).isoformat(),
            **fields, "run_id": run_id, "sequence": sequence}


@dataclass(slots=True)
class _Stream:
    run_id: str
    path: Path | None
    history: list[dict] = field(default_factory=list)
    subscribers: set = field(default_factory=set)
    generation: tuple | None = None
    owner: tuple | None = None
    uncertain: dict | None = None
    sequence: int = 0
    active: bool = False
    finished: bool = False
    cancelling: bool = False
    sealed: bool = False
    lease: int | None = None

    def check_owner(self):
        parent = self.path.parent
        if parent.is_symlink() or parent.parent.is_symlink():
            raise ValueError("Invalid workflow history path")
        try:
            info = parent.lstat()
        except FileNotFoundError:
            if self.owner is None:
                return
            raise
        identity = info.st_dev, info.st_ino
        if self.owner is not None and identity != self.owner:
            raise ValueError("The workflow owner changed")
        self.owner = identity

    def validate_extension(self, rows):
        sequence = self.sequence
        for event in rows:
            if event.get("run_id", self.run_id) != self.run_id:
                raise ValueError("Workflow history belongs to another run")
            number = event.get("sequence", sequence)
            if type(number) is not int or number < sequence:
                raise ValueError("Invalid workflow sequence")
            event_name(event)
            sequence = number + 1

    def accept(self, event):
        if self.sealed:
            return
        self.sequence = event.get("sequence", self.sequence) + 1
        self.sealed = terminal_status(event) is not None
        if event.get("event") == "workflow_cancel_requested" and event.get("status") == "cancelling":
            self.cancelling = True
        self.history.append(event)
        for sub in self.subscribers:
            sub.put(dict(event))
            if self.sealed:
                sub.put(None)

    def refresh(self):
        if self.path is None:
            return
        self.check_owner()
        try:
            current = journal_generation(self.path.lstat())
        except FileNotFoundError:
            if self.generation is None:
                return
            raise
        if self.generation == current:
            return
        previous = self.generation
        if previous and (previous[:2] != current[:2] or previous[2] >= current[2]):
            raise ValueError("Reopen the replaced workflow history")
        start = previous[2] if previous else 0
        with journal_file(self.path) as reader:
            reader.seek(start)
            data = reader.read(current[2] - start)
            rows = parse_jsonl(data, strict=True)
            for stat in (os.fstat(reader.fileno()), self.path.lstat()):
                observed = journal_generation(stat)
                if (observed != current and (observed[:2] != current[:2] or observed[2] <= current[2])
                        or len(data) != current[2] - start):
                    raise ValueError("Workflow history changed during replay")
        self.check_owner()
        self.validate_extension(rows)
        for event in rows:
            self.accept(event)
        self.generation = current


def _append_history(state, fields):
    state.check_owner()
    with jsonl_writer(state.path, events=True) as publish:
        state.refresh()
        if state.sealed:
            return
        if state.uncertain is not None:
            same = state.uncertain == fields
            state.uncertain = None
            if same:
                return
        event = progress_event(state.run_id, state.sequence, fields)
        try:
            publish(event)
        except JournalPublishedError:
            state.refresh()
            if state.history and state.history[-1] == event:
                state.uncertain = dict(fields)
            raise
        state.generation = journal_generation(state.path.lstat())
        state.accept(event)


class EventManager:
    def __init__(self, max_workers: int = 1) -> None:
        self._lock = threading.RLock()
        self._streams = {}
        self._pending = 0
        self._max_workers = max_workers
        self._executor = ThreadPoolExecutor(max_workers=max_workers)

    def _key(self, key):
        if isinstance(key, tuple):
            return key
        matches = [k for k in self._streams if k[0] == key]
        if len(matches) > 1:
            raise ValueError("Specify the project for this run")
        return matches[0] if matches else (key, None)

    def _stream(self, key):
        key = self._key(key)
        if key not in self._streams:
            self._streams[key] = _Stream(*key)
        return self._streams[key]

    def try_acquire_slot(self):
        with self._lock:
            if self._pending + sum(s.active and not s.finished for s in self._streams.values()) >= self._max_workers:
                return False
            self._pending += 1
            return True

    def mark_active(self, key):
        with self._lock:
            state = self._stream(key)
            if state.active or state.sealed:
                raise ValueError("A workflow may start only once")
            if state.path is not None:
                from .services.pinned_run_directory import claim_run

                state.check_owner()
                lease = claim_run(state.path.parent, starting=True)
                try:
                    state.refresh()
                    if state.sealed:
                        raise ValueError("A terminal workflow cannot be restarted")
                except BaseException:
                    os.close(lease)
                    raise
                state.lease = lease
            state.active = True
            if self._pending:
                self._pending -= 1

    @contextmanager
    def publishing_terminal(self, key):
        with self._lock:
            yield
            self.mark_finished(key)

    def mark_finished(self, key):
        with self._lock:
            state = self._streams.get(self._key(key))
            if state and state.active:
                state.finished = True

    def release_slot(self, key, *, return_reservation=False):
        with self._lock:
            if key is None:
                if self._pending:
                    self._pending -= 1
                return
            key = self._key(key)
            state = self._streams.get(key)
            if not state or not state.active:
                return
            if return_reservation:
                self._pending += 1
            state.active = state.cancelling = False
            if state.lease is not None:
                os.close(state.lease)
                state.lease = None
            if not state.sealed:
                for sub in state.subscribers:
                    sub.put(None)
            if not state.subscribers and state.path is not None:
                self._streams.pop(key)

    def is_active(self, key):
        with self._lock:
            state = self._streams.get(self._key(key))
            return bool(state and state.active)

    def request_cancel(self, key):
        with self._lock:
            state = self._streams.get(self._key(key))
            if not state or not state.active or state.finished or state.sealed:
                return False
            if not state.cancelling:
                self.emit(key, {"event": "workflow_cancel_requested", "status": "cancelling",
                                "message": "Cancellation requested. The worker will stop at its next checkpoint."})
            return state.cancelling

    def is_cancel_requested(self, key):
        with self._lock:
            state = self._streams.get(self._key(key))
            return bool(state and state.cancelling)

    @property
    def executor(self):
        return self._executor

    def register_run(self, run_id, history_path=None):
        with self._lock:
            key = self._key(run_id) if history_path is None else (
                run_id, run_key(run_id, history_path.parent)[1].with_name(history_path.name))
            self._stream(key)
            return key

    def subscribe(self, key):
        with self._lock:
            state = self._stream(key)
            try:
                state.refresh()
            except BaseException:
                if not state.active and not state.subscribers:
                    self._streams.pop(self._key(key))
                raise
            sub = queue.Queue()
            state.subscribers.add(sub)
            if state.sealed:
                sub.put(None)
            return sub, [dict(e) for e in state.history]

    def refresh(self, key):
        with self._lock:
            self._stream(key).refresh()

    def subscriber_count(self, key):
        with self._lock:
            state = self._streams.get(self._key(key))
            return len(state.subscribers) if state else 0

    def unsubscribe(self, key, subscriber):
        with self._lock:
            key = self._key(key)
            state = self._streams.get(key)
            if state:
                state.subscribers.discard(subscriber)
                if not state.active and not state.subscribers:
                    self._streams.pop(key)

    def emit(self, key, fields):
        with self._lock:
            state = self._stream(key)
            if state.sealed:
                return
            if state.path is not None:
                _append_history(state, fields)
            else:
                state.accept(progress_event(state.run_id, state.sequence, fields))

    def emit_terminal(self, key, status, message):
        if status not in TERMINAL_RUN_STATUSES:
            raise ValueError("Unknown workflow status")
        self.emit(key, {"event": f"workflow_{status}", "message": message, "status": status})

    def _reset_for_testing(self):
        with self._lock:
            for state in self._streams.values():
                if state.lease is not None:
                    os.close(state.lease)
            self._streams.clear()
            self._pending = 0


_event_manager = None
_manager_lock = threading.Lock()


def get_event_manager() -> EventManager:
    global _event_manager
    with _manager_lock:
        if _event_manager is None:
            _event_manager = EventManager()
        return _event_manager
