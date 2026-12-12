"""Verified dataset sources, decoded once per content and kept within a byte budget.

Hashing and decoding use the same open file. Before publishing a result, verify that the
file and its dtype sidecar still match the generations used to read it. The Data view pages
across requests. Each confirmed workflow may retain just its last verified source.
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import pandas as pd

from .specs import DataColumnCastValidationError

MAX_CACHED_BYTES = 512 * 2**20
_MAX_VERIFIED = 512
_FileState = tuple[int, int, int, int, int]
_lock = threading.Lock()
_verified: OrderedDict[tuple[str, _FileState], str] = OrderedDict()
_frames: OrderedDict[tuple[str, str, _FileState | None], tuple[pd.DataFrame, int]] = OrderedDict()
_cached_bytes = 0


SourceGeneration = tuple[Path, _FileState, Path, _FileState | None]


@dataclass(slots=True)
class _WorkflowSlot:
    entry: tuple[SourceGeneration, str, pd.DataFrame] | None = None


_workflow_frame: ContextVar[_WorkflowSlot | None] = ContextVar("workflow_frame", default=None)


@contextmanager
def workflow_source_scope(*, enabled: bool = True):
    """Give one confirmation a private slot. Only copy-on-write views can share it."""
    copy_on_write = int(pd.__version__.split(".")[0]) >= 3 or pd.options.mode.copy_on_write is True
    slot = _WorkflowSlot() if enabled and copy_on_write else None
    token = _workflow_frame.set(slot)
    try:
        yield
    finally:
        _workflow_frame.reset(token)
        if slot is not None:
            slot.entry = None


def _state(stat: os.stat_result) -> _FileState:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _path_state(path: Path) -> _FileState | None:
    try:
        return _state(path.stat())
    except FileNotFoundError:
        return None


def source_generation(path: Path, schema_path: Path) -> SourceGeneration:
    data = _path_state(path)
    if data is None:
        raise DataColumnCastValidationError("source artifact fingerprint changed during read")
    return path, data, schema_path, _path_state(schema_path)


def load_verified_frame(
    path: Path,
    schema_path: Path,
    expected_sha: str | None,
    read: Callable[[BinaryIO], pd.DataFrame],
    *,
    cached: bool,
) -> tuple[str, pd.DataFrame]:
    """Return a verified digest and its decoded table, optionally reusing a cached frame."""
    global _cached_bytes
    try:
        stream = path.open("rb")
    except (FileNotFoundError, IsADirectoryError) as exc:
        raise DataColumnCastValidationError("source artifact fingerprint changed during read") from exc
    with stream:
        file_state = _state(os.fstat(stream.fileno()))
        schema_state = _path_state(schema_path)
        digest_key = (str(path), file_state)
        try:
            slot = None if cached else _workflow_frame.get()
            workflow_key = (path, file_state, schema_path, schema_state)
            prior = slot.entry if slot is not None else None
            if prior is not None and prior[0] != workflow_key:
                prior = None
            digest = prior[1] if prior is not None else None
            if cached:
                with _lock:
                    digest = _verified.get(digest_key)
            if digest is None:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if expected_sha and expected_sha != digest:
                raise DataColumnCastValidationError("source artifact fingerprint changed")
            if prior is not None:
                return digest, prior[2].copy(deep=False)
            if not cached and slot is None:
                stream.seek(0)
                return digest, read(stream)

            frame_key = (str(path), digest, schema_state)
            if slot is not None:
                slot.entry = None
                entry = None
            else:
                with _lock:
                    entry = _frames.get(frame_key)
            if entry is None:
                stream.seek(0)
                frame = read(stream)
                size = int(frame.memory_usage(index=True, deep=True).sum())
            else:
                frame, size = entry
        finally:
            if (
                _state(os.fstat(stream.fileno())) != file_state
                or _path_state(path) != file_state
                or _path_state(schema_path) != schema_state
            ):
                raise DataColumnCastValidationError("source artifact fingerprint changed during read")

    if slot is not None:
        if size <= MAX_CACHED_BYTES:
            slot.entry = (workflow_key, digest, frame)
            return digest, frame.copy(deep=False)
        return digest, frame

    with _lock:
        _verified[digest_key] = digest
        _verified.move_to_end(digest_key)
        while len(_verified) > _MAX_VERIFIED:
            _verified.popitem(last=False)
        if size <= MAX_CACHED_BYTES:
            if frame_key not in _frames:
                _frames[frame_key] = (frame, size)
                _cached_bytes += size
            _frames.move_to_end(frame_key)
            while _cached_bytes > MAX_CACHED_BYTES and _frames:
                _, (_, evicted) = _frames.popitem(last=False)
                _cached_bytes -= evicted
    return digest, frame.copy(deep=False)


def clear() -> None:
    global _cached_bytes
    with _lock:
        _verified.clear()
        _frames.clear()
        _cached_bytes = 0


def cached_bytes() -> int:
    return _cached_bytes
