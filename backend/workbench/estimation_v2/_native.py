"""Admit the native estimation library and bind its C signatures."""
import ctypes
from functools import lru_cache
from pathlib import Path

from .. import native_build


@lru_cache(maxsize=1)
def library():
    module = Path(__file__).resolve().parents[3] / "native" / "estimation"
    out = native_build.default_output(module)
    library_path = out / native_build.artifact_names(module)[0]
    before = library_path.stat()
    native_build.verify_build(module, out)
    lib = ctypes.CDLL(str(library_path))
    after = library_path.stat()
    if (before.st_dev, before.st_ino, before.st_ctime_ns) != (after.st_dev, after.st_ino, after.st_ctime_ns):
        raise native_build.NativeBuildError("estimation library changed during admission")
    lib.arboris_estimation_abi.argtypes = []
    lib.arboris_estimation_abi.restype = ctypes.c_uint32
    if lib.arboris_estimation_abi() != 1:
        raise native_build.NativeBuildError("unsupported estimation ABI")
    double = ctypes.POINTER(ctypes.c_double)
    lib.arboris_estimation_iv.argtypes = [ctypes.c_size_t] * 3 + [double] * 4
    lib.arboris_estimation_iv.restype = ctypes.c_int32
    lib.arboris_estimation_iv_moments.argtypes = [ctypes.c_size_t] * 3 + [double] * 6
    lib.arboris_estimation_iv_moments.restype = ctypes.c_int32
    lib.arboris_estimation_iv_stages.argtypes = (
        [ctypes.c_size_t] * 4 + [double] * 9 + [ctypes.POINTER(ctypes.c_uint8)])
    lib.arboris_estimation_iv_stages.restype = ctypes.c_int32
    lib.arboris_estimation_first_stages.argtypes = (
        [ctypes.c_size_t] * 3 + [double] * 5 + [ctypes.POINTER(ctypes.c_uint8)])
    lib.arboris_estimation_first_stages.restype = ctypes.c_int32
    lib.arboris_estimation_excluded_wald.argtypes = [ctypes.c_size_t] * 2 + [double] * 3
    lib.arboris_estimation_excluded_wald.restype = ctypes.c_int32
    lib.arboris_estimation_ols_residual_bread.argtypes = [ctypes.c_size_t] * 2 + [double] * 5
    lib.arboris_estimation_ols_residual_bread.restype = ctypes.c_int32
    lib.arboris_estimation_linear.argtypes = [ctypes.c_size_t] * 2 + [double] * 4
    lib.arboris_estimation_linear.restype = ctypes.c_int32
    lib.arboris_estimation_ols_moments.argtypes = [ctypes.c_size_t] * 2 + [double] * 6
    lib.arboris_estimation_ols_moments.restype = ctypes.c_int32
    lib.arboris_estimation_ols_projection.argtypes = lib.arboris_estimation_ols_moments.argtypes
    lib.arboris_estimation_ols_projection.restype = ctypes.c_int32
    lib.arboris_estimation_projection.argtypes = [ctypes.c_size_t] * 2 + [double] * 2
    lib.arboris_estimation_projection.restype = ctypes.c_int32
    lib.arboris_estimation_poisson.argtypes = [ctypes.c_size_t] * 2 + [double] * 3 + [ctypes.POINTER(ctypes.c_size_t)]
    lib.arboris_estimation_poisson.restype = ctypes.c_int32
    lib.arboris_estimation_poisson_moments.argtypes = [*lib.arboris_estimation_poisson.argtypes, double, double]
    lib.arboris_estimation_poisson_moments.restype = ctypes.c_int32
    lib.arboris_estimation_poisson_information.argtypes = [*lib.arboris_estimation_poisson.argtypes, double]
    lib.arboris_estimation_poisson_information.restype = ctypes.c_int32
    lib.arboris_poisson_fit_statistics.argtypes = [ctypes.c_size_t] * 2 + [double] * 5
    lib.arboris_poisson_fit_statistics.restype = ctypes.c_int32
    lib.arboris_logit_paired_change.argtypes = [ctypes.c_size_t] * 2 + [double] * 4
    lib.arboris_logit_paired_change.restype = ctypes.c_int32
    size = ctypes.c_size_t
    codes = ctypes.POINTER(size)
    lib.arboris_estimation_two_way_within.argtypes = [size] * 5 + [codes, codes, double, codes, ctypes.POINTER(ctypes.c_uint8)]
    lib.arboris_estimation_two_way_within.restype = ctypes.c_int32
    lib.arboris_estimation_within_slopes.argtypes = [size] * 3 + [double] * 5
    lib.arboris_estimation_within_slopes.restype = ctypes.c_int32
    lib.arboris_estimation_two_way_components.argtypes = [size] * 3 + [codes] * 3
    lib.arboris_estimation_two_way_components.restype = ctypes.c_int32
    lib.arboris_estimation_within_cycles.argtypes = [size] * 3 + [codes, codes, double]
    lib.arboris_estimation_within_cycles.restype = ctypes.c_int32
    return lib
