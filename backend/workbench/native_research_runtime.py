"""Checked bridge to the interpreter-independent research runtime."""
import ctypes as c
from contextlib import contextmanager
from functools import lru_cache
import json
import os
from pathlib import Path
from threading import get_ident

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
    if lib.arboris_research_abi() != 1:
        raise NativeBuildError("Unexpected research ABI. Rebuild with native/research/build.py.")
    lib.arboris_research_contract.argtypes = ()
    lib.arboris_research_contract.restype = c.c_char_p
    lib.arboris_rpc.argtypes = (c.POINTER(c.c_uint8), c.c_uint64, c.c_char_p, c.c_size_t, _Emit)
    lib.arboris_journal_latest.argtypes = (c.c_char_p, c.c_size_t, c.c_size_t, _Emit)
    lib.arboris_journal_open.argtypes = (c.c_char_p, c.c_size_t, c.POINTER(c.c_void_p))
    lib.arboris_journal_close.argtypes = (c.c_void_p,)
    lib.arboris_journal_close.restype = None
    lib.arboris_journal_publish.argtypes = (c.c_void_p, c.c_char_p, c.c_size_t)
    return lib


@lru_cache(maxsize=1)
def contract():
    return json.loads(library().arboris_research_contract())


class Protocol:
    IGNORE, REPLY, LIST, CALL, RESULT, ERROR = range(6)

    def __init__(self):
        self._phase = c.c_uint8()
        output = self._output = []
        self._emit = _Emit(lambda kind, ptr, size: output.append(c.string_at(ptr, size)))

    def receive(self, line, *, expected=0):
        kind = library().arboris_rpc(c.byref(self._phase), expected, line, len(line), self._emit)
        result = self._output.pop() if self._output else None
        if kind < 0 or (kind in (self.ERROR, self.REPLY) and result is None):
            raise RuntimeError("Invalid protocol state")
        if kind == self.ERROR:
            raise RuntimeError(result.decode())
        return kind, result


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
    return json.loads(parts[0]), parts[1].decode() or None


def _check(code, path):
    if code == -2:
        raise ValueError(f"Repair the incomplete JSONL tail before appending: {path}")
    if code:
        raise OSError(code, os.strerror(code) if code > 0 else "Invalid journal operation", path)


@contextmanager
def journal(path):
    def publish(row):
        if owner != get_ident() or not handle.value:
            raise RuntimeError("Publish from the thread holding the open journal")
        _check(lib.arboris_journal_publish(handle, row, len(row)), path)

    lib, owner = library(), get_ident()
    raw, handle = os.fsencode(path), c.c_void_p()
    _check(lib.arboris_journal_open(raw, len(raw), c.byref(handle)), path)
    try:
        yield publish
    finally:
        lib.arboris_journal_close(handle)
        handle.value = None
