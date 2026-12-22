"""Checked bridge to the interpreter-independent research runtime."""
import ctypes as c
from contextlib import contextmanager
from functools import lru_cache
from io import BytesIO
import json
import os
import struct
from pathlib import Path
from threading import Lock, get_ident

from .canonical import load_request_json
from .native_build import NativeBuildError, verify_build


_Emit = c.CFUNCTYPE(None, c.c_int, c.c_void_p, c.c_size_t)


@lru_cache(maxsize=1)
def library():
    root = Path(__file__).resolve().parents[2]
    out = root / "local/native-research"
    record = verify_build(root / "native/research", out)
    lib = c.CDLL(record["binary"])
    lib.arboris_research_abi.argtypes = []
    lib.arboris_research_abi.restype = c.c_uint32
    if lib.arboris_research_abi() != 2:
        raise NativeBuildError("Unexpected research ABI. Rebuild with native/research/build.py.")
    lib.arboris_research_contract.argtypes = ()
    lib.arboris_research_contract.restype = c.c_char_p
    lib.arboris_rpc.argtypes = (c.POINTER(c.c_uint8), c.c_uint64, c.c_char_p, c.c_size_t, _Emit)
    lib.arboris_journal_latest.argtypes = (c.c_char_p, c.c_size_t, c.c_size_t, _Emit)
    lib.arboris_journal_open.argtypes = (c.c_char_p, c.c_size_t, c.POINTER(c.c_void_p))
    lib.arboris_journal_append_locked.argtypes = (c.c_int, c.c_uint64, c.c_uint64, c.c_char_p, c.c_size_t)
    lib.arboris_journal_close.argtypes = (c.c_void_p,)
    lib.arboris_journal_close.restype = None
    lib.arboris_journal_publish.argtypes = (c.c_void_p, c.c_char_p, c.c_size_t)
    lib.arboris_journal_append_event.argtypes = lib.arboris_journal_publish.argtypes
    lib.arboris_journal_publish_batch.argtypes = lib.arboris_journal_publish.argtypes
    lib.arboris_interrupted_event.argtypes = c.c_char_p, c.c_size_t
    lib.arboris_interrupted_event.restype = c.c_bool
    return lib


@lru_cache(maxsize=1)
def contract():
    return json.loads(library().arboris_research_contract())


_RPC_NUMBER = {b"i": "<q", b"u": "<Q", b"d": "<d"}


def _rpc_field(read, tag):
    if tag == b"{":
        fields = {}
        while (field := read(1)) != b"}":
            key = _rpc_field(read, field)
            fields[key] = _rpc_field(read, read(1))
        return fields
    if tag == b"[":
        return [_rpc_field(read, item) for item in iter(lambda: read(1), b"]")]
    if tag in (b"s", b"I"):
        length, = struct.unpack("<I", read(4))
        data = read(length)
        if len(data) != length:
            raise RuntimeError("Truncated native field")
        return data.decode() if tag == b"s" else int(data)
    if tag in _RPC_NUMBER:
        return struct.unpack(_RPC_NUMBER[tag], read(8))[0]
    if tag in (b"f", b"t", b"n"):
        return None if tag == b"n" else tag == b"t"
    raise RuntimeError("Invalid native field")


def _rpc_object(frame):
    """Build Python containers from one depth-bounded native visitor stream."""
    read = BytesIO(frame).read
    result = _rpc_field(read, read(1))
    if not isinstance(result, dict) or read(1):
        raise RuntimeError("Invalid native RPC object")
    return result


class Protocol:
    IGNORE, REPLY, LIST, CALL, RESULT, ERROR = range(6)

    def __init__(self):
        self._phase = c.c_uint8()
        self._lock = Lock()
        output = self._output = []
        self._emit = _Emit(lambda kind, ptr, size: output.append(c.string_at(ptr, size)))

    def receive(self, line, *, expected=0):
        if type(expected) is not int or not 0 <= expected < 2**64:
            raise ValueError("Expected an unsigned response ID")
        with self._lock:
            self._output.clear()
            kind = library().arboris_rpc(c.byref(self._phase), expected, line, len(line), self._emit)
            result = self._output.pop() if self._output else None
        if kind not in range(6) or (kind == self.IGNORE) != (result is None):
            raise RuntimeError("Invalid protocol state")
        if kind == self.ERROR:
            raise RuntimeError(result.decode())
        return kind, result if kind in (self.REPLY, self.IGNORE) else _rpc_object(result)


def interrupted_event(line):
    return library().arboris_interrupted_event(line, len(line))


def latest(path, kind):
    raw, parts = os.fsencode(path), {}
    tag = contract()["journal_views"].index(kind)
    emit = _Emit(lambda field, ptr, n: parts.__setitem__(field, c.string_at(ptr, n)))
    code = library().arboris_journal_latest(raw, len(raw), tag, emit)
    if code == -2:
        raise ValueError(f"Invalid operation journal at {path}")
    _check(code, path)
    if not parts:
        return None, None
    selected = load_request_json(parts[0])
    if kind == "review":
        return selected, load_request_json(parts[1]) if parts[1] else None
    return selected, parts[1].decode() or None


class JournalPublishedError(OSError):
    """The new generation is visible. Check its receipt before retrying."""


def _check(code, path):
    if code == -3:
        raise JournalPublishedError(f"Journal published but durability unconfirmed. Reconcile before retrying: {path}")
    if code == -2:
        raise ValueError(f"Repair the incomplete JSONL tail before appending: {path}")
    if code:
        raise OSError(code, os.strerror(code) if code > 0 else "Invalid journal operation", path)


def append_locked(fd, path, start, limit, rows):
    if not 0 <= start <= limit < 2 ** 64 or len(rows) >= limit - start:
        raise ValueError("journal is too large")
    _check(library().arboris_journal_append_locked(fd, start, limit, rows, len(rows)), path)


@contextmanager
def journal(path, *, events=False, batch=False):
    def publish(row):
        if owner != get_ident() or not handle.value:
            raise RuntimeError("Publish from the thread holding the open journal")
        _check(write(handle, row, len(row)), path)

    lib, owner = library(), get_ident()
    if batch and events:
        raise ValueError("Use separate journals for streamed events and atomic batches")
    write = lib.arboris_journal_append_event if events else (
        lib.arboris_journal_publish_batch if batch else lib.arboris_journal_publish)
    raw, handle = os.fsencode(path), c.c_void_p()
    _check(lib.arboris_journal_open(raw, len(raw), c.byref(handle)), path)
    try:
        yield publish
    finally:
        lib.arboris_journal_close(handle)
        handle.value = None
