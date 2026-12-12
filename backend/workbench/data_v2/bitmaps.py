"""Registered sample bitmap ABI, with the NumPy reference for unbuilt installations."""
import ctypes
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..native_build import NativeBuildError, verify_build


@lru_cache(maxsize=1)
def library():
    root = Path(__file__).resolve().parents[3]
    out = root / "local/native-data-core"
    if not out.exists():
        return None
    record = verify_build(root / "native/data_core", out)
    lib = ctypes.CDLL(record["binary"])
    lib.arboris_data_abi_version.argtypes = []
    lib.arboris_data_abi_version.restype = ctypes.c_uint32
    if lib.arboris_data_abi_version() != 1:
        raise NativeBuildError("unexpected registered data ABI")
    ptr, size = ctypes.c_void_p, ctypes.c_size_t
    lib.arboris_data_pack.argtypes = [ptr, size, ptr, size]
    lib.arboris_data_pack.restype = ctypes.c_int32
    lib.arboris_data_positions.argtypes = [ptr, size, size, ptr, size]
    lib.arboris_data_positions.restype = ctypes.c_int64
    lib.arboris_data_retains_flagged.argtypes = [ptr, size, ptr, size, ptr, size, size]
    lib.arboris_data_retains_flagged.restype = ctypes.c_int32
    lib.arboris_data_distinct3.argtypes = [ptr, size, ctypes.c_uint8]
    lib.arboris_data_distinct3.restype = ctypes.c_int32
    return lib


def pack(valid):
    if valid.ndim != 1 or valid.dtype != np.bool_:
        raise ValueError("expected a boolean validity vector")
    lib = library()
    if lib is None:
        return np.packbits(valid, bitorder="little")
    flags = np.ascontiguousarray(valid).view(np.uint8)
    packed = np.empty((flags.size + 7) // 8, dtype=np.uint8)
    if lib.arboris_data_pack(flags.ctypes.data, flags.size, packed.ctypes.data, packed.size) != 0:
        if flags.max(initial=0) > 1:
            return np.packbits(flags, bitorder="little")
        raise ValueError("invalid registered column validity flags")
    return packed


def positions(bitmap, rows):
    if (rows < 0 or bitmap.dtype != np.uint8 or bitmap.ndim != 1
            or bitmap.size != (rows + 7) // 8):
        raise ValueError("invalid registered bitmap dimensions")
    if rows % 8 and int(bitmap[-1]) >> (rows % 8):
        raise ValueError("invalid registered bitmap padding")
    lib = library()
    if lib is None:
        return np.flatnonzero(np.unpackbits(bitmap, bitorder="little", count=rows))
    bits = np.ascontiguousarray(bitmap)
    args = (bits.ctypes.data, bits.size, rows)
    count = lib.arboris_data_positions(*args, None, 0)
    if not 0 <= count <= rows:
        raise ValueError("invalid registered bitmap")
    result = np.empty(count, dtype=np.int64)
    if lib.arboris_data_positions(*args, result.ctypes.data, count) != count:
        raise ValueError("invalid registered position buffer")
    return result
