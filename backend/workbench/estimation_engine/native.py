"""In-process calls into the native engine library (native/engine, built by native/engine/build.py).

An absent library means the fast engine is unavailable and the reference runs. A library with
another ABI is an error: it was built from different sources and must be rebuilt.
"""
from __future__ import annotations

import ctypes
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any

import numpy as np

ABI_VERSION = 1
STATUS_OK = 0
STATUS_NOT_IDENTIFIED = 2
COVARIANCE_CODES = {"unadjusted": 0, "robust": 1}
MAX_THREADS = 8
_NAME = "libarboris_engine." + {"darwin": "dylib", "win32": "dll"}.get(sys.platform, "so")
_DOUBLE = ctypes.POINTER(ctypes.c_double)
_COLUMNS = ctypes.POINTER(_DOUBLE)
_SIZE = ctypes.c_size_t


def library_directory() -> Path:
    return Path(__file__).resolve().parents[3] / "local/native-engine"


def _open(path: Path):
    library = ctypes.CDLL(str(path))
    library.arboris_engine_abi.restype = ctypes.c_int32
    if library.arboris_engine_abi() != ABI_VERSION:
        raise RuntimeError("native engine ABI mismatch; rebuild with native/engine/build.py")
    library.arboris_iv_2sls_output_len.argtypes = [_SIZE, _SIZE]
    library.arboris_iv_2sls_output_len.restype = _SIZE
    library.arboris_iv_2sls.argtypes = [_SIZE, _DOUBLE, _COLUMNS, _SIZE, _COLUMNS, _SIZE, _COLUMNS, _SIZE,
                                        ctypes.c_int32, _SIZE, _DOUBLE, _SIZE]
    library.arboris_iv_2sls.restype = ctypes.c_int32
    return library


@lru_cache(maxsize=1)
def _loaded() -> tuple[Any, dict[str, Any]] | None:
    path = library_directory() / _NAME
    if not path.is_file():
        return None
    library = _open(path)
    manifest_path = library_directory() / "build-manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return library, {"abi": ABI_VERSION, "binary_sha256": digest, "source_sha256": manifest.get("source_sha256")}


def available() -> bool:
    return _loaded() is not None


def build_record() -> dict[str, Any] | None:
    loaded = _loaded()
    return None if loaded is None else dict(loaded[1])


def _column_pointers(columns: list[np.ndarray]):
    array = (_DOUBLE * max(len(columns), 1))()
    for index, column in enumerate(columns):
        array[index] = column.ctypes.data_as(_DOUBLE)
    return array


def _threads(rows: int) -> int:
    return 1 if rows < 200_000 else min(MAX_THREADS, os.cpu_count() or 1)


def iv_2sls(y: np.ndarray, exog: list[np.ndarray], endog: list[np.ndarray], instruments: list[np.ndarray],
            covariance: str) -> np.ndarray | None:
    """The engine's output vector (layout in native/engine/src/lib.rs), or None when the data do not identify the model."""
    loaded = _loaded()
    if loaded is None:
        raise RuntimeError("native engine is not built")
    library = loaded[0]
    contiguous = [np.ascontiguousarray(column, dtype=float) for column in (y, *exog, *endog, *instruments)]
    y, rest = contiguous[0], contiguous[1:]
    exog, endog, instruments = rest[:len(exog)], rest[len(exog):len(exog) + len(endog)], rest[len(exog) + len(endog):]
    out = np.empty(library.arboris_iv_2sls_output_len(len(exog), len(endog)))
    status = library.arboris_iv_2sls(
        len(y), y.ctypes.data_as(_DOUBLE), _column_pointers(exog), len(exog), _column_pointers(endog), len(endog),
        _column_pointers(instruments), len(instruments), COVARIANCE_CODES[covariance], _threads(len(y)),
        out.ctypes.data_as(_DOUBLE), len(out))
    if status == STATUS_NOT_IDENTIFIED:
        return None
    if status != STATUS_OK:
        raise RuntimeError(f"native engine failed with status {status}")
    return out
