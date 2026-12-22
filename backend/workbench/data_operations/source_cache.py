"""Verified dataset sources, decoded once per content and kept within a byte budget.

Hashing and decoding use the same open file. Before publishing a result, verify that the
file and its dtype sidecar still match the generations used to read it. The Data view pages
across requests. Each confirmed workflow may retain just its last verified source.
"""

from __future__ import annotations

import errno
import hashlib
import os
import threading
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG
from typing import BinaryIO
from weakref import WeakValueDictionary

import pandas as pd

from .specs import DataColumnCastValidationError

MAX_CACHED_BYTES = 512 * 2**20
_MAX_VERIFIED = 512
_FileState = tuple[int, int, int, int, int]
SourceGeneration = tuple[Path, _FileState, Path, _FileState | None]


@dataclass(slots=True, eq=False)
class _WorkflowSlot:
    closed: bool = False
    revision: int = 0


@dataclass(slots=True)
class _Entry:
    generation: SourceGeneration
    digest: str
    frame: pd.DataFrame
    size: int


_lock = threading.Lock()
_readers = WeakValueDictionary()
_verified: OrderedDict[tuple[Path, _FileState], str] = OrderedDict()
_frames: OrderedDict[tuple[Path, Path] | _WorkflowSlot, _Entry] = OrderedDict()
_cached_bytes = 0
_epoch = 0
_workflow_frame: ContextVar[_WorkflowSlot | None] = ContextVar("workflow_frame", default=None)


def _copy_on_write():
    return int(pd.__version__.split(".")[0]) >= 3 or pd.options.mode.copy_on_write is True


def _discard(key):
    global _cached_bytes
    if (entry := _frames.pop(key, None)) is not None:
        _cached_bytes -= entry.size


@contextmanager
def workflow_source_scope(*, enabled: bool = True, reuse=False):
    """An isolated workflow frame competes for space with pages and other workflows."""
    if enabled and reuse and (active := _workflow_frame.get()) is not None and not active.closed:
        yield
        return
    slot = _WorkflowSlot() if enabled and _copy_on_write() else None
    token = _workflow_frame.set(slot)
    try:
        yield
    finally:
        _workflow_frame.reset(token)
        if slot is not None:
            with _lock:
                slot.closed = True
                _discard(slot)


def _state(stat: os.stat_result) -> _FileState:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _path_state(path: Path) -> _FileState | None:
    try:
        state = path.lstat()
    except FileNotFoundError:
        return None
    if not S_ISREG(state.st_mode):
        raise DataColumnCastValidationError("source artifact fingerprint changed during read")
    return _state(state)


def open_source(path: Path) -> BinaryIO:
    def opener(name, flags):
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))

    try:
        stream = open(path, "rb", opener=opener)
    except OSError as exc:
        if exc.errno not in {errno.ELOOP, errno.ENOTDIR, errno.EISDIR, errno.ENXIO}:
            raise
        raise DataColumnCastValidationError("source artifact fingerprint changed during read") from exc
    try:
        state = os.fstat(stream.fileno())
        if not S_ISREG(state.st_mode) or (not hasattr(os, "O_NOFOLLOW") and _path_state(path) != _state(state)):
            raise DataColumnCastValidationError("source artifact fingerprint changed during read")
        return stream
    except BaseException:
        stream.close()
        raise


def dataset_graph(run_root):
    """Only share small graphs in one compilation. Never expose cached mutable mappings."""
    from copy import deepcopy
    from ..graph_store import GraphStore
    from ..research_contracts import current_compilation

    path = run_root / "graph.json"
    state = _path_state(path)
    scope = current_compilation()
    key = "graph", path, state
    if scope and (graph := scope.owner_metadata.get(key)) is not None:
        return deepcopy(graph)
    graph = GraphStore(run_root.parent).read(run_root.name)
    if state != _path_state(path):
        raise DataColumnCastValidationError("source graph changed during review")
    if scope and scope.active and state and state[2] <= 65536 and len(scope.owner_metadata) < 8:
        scope.owner_metadata[key] = deepcopy(graph)
    return graph


def schema_snapshot(path, *, include_bytes=False):
    """Share immutable type metadata only for one unchanged file in the current compilation."""
    from ..research_contracts import current_compilation

    state = _path_state(path)
    if state is None:
        return None, None
    scope = current_compilation()
    key = "schema", path, state
    if scope and (saved := scope.owner_metadata.get(key)):
        return saved
    with open_source(path) as stream:
        if state[2] <= 256 * 1024 or include_bytes:
            raw = stream.read()
            digest = hashlib.sha256(raw).hexdigest()
        else:
            digest, raw = hashlib.file_digest(stream, "sha256").hexdigest(), None
        if state != _state(os.fstat(stream.fileno())) or state != _path_state(path):
            raise DataColumnCastValidationError("source column types changed during read")
    if scope and scope.active and len(scope.owner_metadata) < 8 and raw is not None and len(raw) <= 256 * 1024:
        scope.owner_metadata[key] = digest, raw
    return digest, raw


def source_generation(path: Path, schema_path: Path) -> SourceGeneration:
    data = _path_state(path)
    if data is None:
        raise DataColumnCastValidationError("source artifact fingerprint changed during read")
    return path, data, schema_path, _path_state(schema_path)


def dataset_export_fingerprint(run: Path, digest: str, table: SourceGeneration) -> str:
    generation = hashlib.sha256(digest.encode("ascii"))
    for state in (table[1], _path_state(run / "run_inputs.json"), table[3]):
        generation.update(b"/" + (":".join(map(str, state)).encode() if state else b"absent"))
    return f"export-v1:{generation.hexdigest()}"


def same_table(generation, digest, *, recheck_metadata):
    path, data, schema, types = generation
    current = source_generation(path, schema)
    if generation == current:
        return True
    if not recheck_metadata or current[1][:3] != data[:3] or current[3] != types:
        return False
    try:
        return verify_table_digest(path, schema, digest) == current
    except (OSError, ValueError):
        return False


def _lookup(generation, page_epoch):
    cached = page_epoch is not None
    key = (generation[0], generation[2]) if cached else _workflow_frame.get()
    if key is None or not _copy_on_write():
        return None, None, None
    with _lock:
        if cached and page_epoch != _epoch:
            return None, None, None
        if not cached:
            if key.closed:
                return None, None, None
            key.revision += 1
        ticket = key, _epoch, None if cached else key.revision
        entry = _frames.get(key)
        if entry is not None:
            if entry.generation == generation:
                _frames.move_to_end(key)
                return ticket, entry.digest, entry.frame
            _discard(key)
        digest = _verified.get(generation[:2]) if cached else None
        return ticket, digest, None


def _publish(ticket, entry):
    global _cached_bytes
    key, epoch, revision = ticket
    with _lock:
        if epoch != _epoch:
            return
        if revision is None:
            if key in _frames and _frames[key].generation != entry.generation:
                return
            identity = entry.generation[:2]
            _verified[identity] = entry.digest
            _verified.move_to_end(identity)
            while len(_verified) > _MAX_VERIFIED:
                _verified.popitem(last=False)
        elif key.closed or revision != key.revision:
            return
        if entry.size > MAX_CACHED_BYTES:
            return
        _discard(key)
        while _frames and _cached_bytes + entry.size > MAX_CACHED_BYTES:
            _discard(next(iter(_frames)))
        _frames[key] = entry
        _cached_bytes += entry.size


def load_verified_frame(
    path: Path,
    schema_path: Path,
    expected_sha: str | None,
    read: Callable[[BinaryIO], pd.DataFrame],
    *,
    cached: bool,
) -> tuple[str, pd.DataFrame]:
    """Serialize page misses per source without blocking unrelated reads, clearing or cancellation."""
    if not cached:
        if _workflow_frame.get() is not None and _copy_on_write():
            generation = source_generation(path, schema_path)
            _, digest, frame = _lookup(generation, None)
            if frame is not None:
                if expected_sha and expected_sha != digest or generation != source_generation(path, schema_path):
                    raise DataColumnCastValidationError("source artifact fingerprint changed")
                return digest, frame.copy(deep=False)
        return _read_verified(path, schema_path, expected_sha, read, None)
    with _lock:
        epoch = _epoch
        identity = epoch, path, schema_path
        gate = _readers.get(identity)
        if gate is None:
            gate = _readers[identity] = threading.RLock()
    with gate:
        return _read_verified(path, schema_path, expected_sha, read, epoch)


def verify_table_digest(path: Path, schema_path: Path, expected_sha: str) -> tuple:
    """Pin the same file generation as a frame read without deserializing the table."""
    from ..research_contracts import current_compilation

    scope = current_compilation()
    generation = source_generation(path, schema_path)
    if scope is None or scope.verified_sources.get(path) != (generation, expected_sha):
        _read_verified(path, schema_path, expected_sha, None, None)
        if source_generation(path, schema_path) != generation:
            raise DataColumnCastValidationError("source artifact fingerprint changed during review")
        if scope is not None:
            scope.verified_sources[path] = generation, expected_sha
    return generation


def _read_verified(path, schema_path, expected_sha, read, page_epoch):
    try:
        stream = open_source(path)
    except (FileNotFoundError, IsADirectoryError) as exc:
        raise DataColumnCastValidationError("source artifact fingerprint changed during read") from exc
    with stream:
        file_state = _state(os.fstat(stream.fileno()))
        generation = path, file_state, schema_path, _path_state(schema_path)
        ticket, digest, frame = _lookup(generation, page_epoch) if read is not None else (None, None, None)
        try:
            if digest is None:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if expected_sha and expected_sha != digest:
                raise DataColumnCastValidationError("source artifact fingerprint changed")
            if read is None:
                return digest, None
            if frame is not None:
                return digest, frame.copy(deep=False)
            stream.seek(0)
            frame = read(stream)
        finally:
            if _state(os.fstat(stream.fileno())) != file_state or source_generation(path, schema_path) != generation:
                raise DataColumnCastValidationError("source artifact fingerprint changed during read")

    if ticket is None:
        return digest, frame
    size = int(frame.memory_usage(index=True, deep=True).sum())
    _publish(ticket, _Entry(generation, digest, frame, size))
    return digest, frame.copy(deep=False)


def clear() -> None:
    global _cached_bytes, _epoch
    with _lock:
        _epoch += 1
        _verified.clear()
        _frames.clear()
        _cached_bytes = 0


def cached_bytes() -> int:
    with _lock:
        return _cached_bytes
