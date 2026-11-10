"""Verified dataset sources, decoded once per content and kept within a byte budget.

The Data view resolved its source by hashing and decoding the whole table, dropped it, and
decoded it again for its page cache (2026-11-06 risk review, finding 6: three pages of one
table cost four full decodes). Only that paging path uses this cache; exports and previews
keep decoding per request and caching nothing between requests.

- ``verified_sha256`` hashes a file once per on-disk state: size, mtime, inode and ctime. A
  write changes ctime, so a changed file is always hashed again; the integrity check stays.
- ``cached_frame`` decodes once per (path, SHA-256) and keeps frames by bytes, not by count.
  Callers get a shallow copy; pandas copy-on-write keeps the cached frame unchanged.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

import pandas as pd

from ..artifacts import sha256_file

MAX_CACHED_BYTES = 512 * 2**20
_MAX_VERIFIED = 512
_lock = threading.Lock()
_verified: OrderedDict[tuple, str] = OrderedDict()
_frames: OrderedDict[tuple[str, str], tuple[pd.DataFrame, int]] = OrderedDict()
_cached_bytes = 0


def _state(path: Path) -> tuple:
    stat = path.stat()
    return (str(path), stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_ctime_ns)


def verified_sha256(path: Path) -> str:
    """SHA-256 of ``path``, hashed again whenever the file's on-disk state changes."""
    key = _state(path)
    with _lock:
        digest = _verified.get(key)
        if digest is not None:
            _verified.move_to_end(key)
            return digest
    digest = sha256_file(path)
    if _state(path) != key:  # written while hashing: do not remember a digest for it
        return digest
    with _lock:
        _verified[key] = digest
        while len(_verified) > _MAX_VERIFIED:
            _verified.popitem(last=False)
    return digest


def cached_frame(path: Path, sha256: str, read: Callable[[Path], pd.DataFrame]) -> pd.DataFrame:
    """The decoded table for this exact content; one decode while it stays in the budget."""
    global _cached_bytes
    key = (str(path), sha256)
    with _lock:
        entry = _frames.get(key)
        if entry is not None:
            _frames.move_to_end(key)
            return entry[0].copy(deep=False)
    frame = read(path)
    size = int(frame.memory_usage(index=True, deep=True).sum())
    if size <= MAX_CACHED_BYTES:
        with _lock:
            if key not in _frames:
                _frames[key] = (frame, size)
                _cached_bytes += size
            while _cached_bytes > MAX_CACHED_BYTES and _frames:
                _, (_, evicted) = _frames.popitem(last=False)
                _cached_bytes -= evicted
    return frame.copy(deep=False)


def clear() -> None:
    global _cached_bytes
    with _lock:
        _verified.clear()
        _frames.clear()
        _cached_bytes = 0


def cached_bytes() -> int:
    return _cached_bytes
