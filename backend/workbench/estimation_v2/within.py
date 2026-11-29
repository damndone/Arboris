"""Two-way within projection on an unweighted, named complete-case sample."""
import ctypes
import operator
from dataclasses import dataclass

import numpy as np
import pandas as pd
from pandas.api.types import is_float_dtype, is_integer_dtype

from ._native import library


@dataclass(frozen=True)
class WithinProjection:
    within: pd.DataFrame
    row_positions: np.ndarray
    sweeps: tuple[int, ...]


def project_two_way_frame(data, *, columns, entity, time, max_sweeps=2000):
    """Return projected columns in input row order, retaining singleton levels."""
    if isinstance(columns, str):
        raise ValueError("columns must be a sequence of column names")
    columns = tuple(columns)
    roles = (*columns, entity, time)
    if not columns or not all(isinstance(name, str) and name for name in roles):
        raise ValueError("projection requires named numeric columns and two group roles")
    if len(set(roles)) != len(roles) or not data.columns.is_unique:
        raise ValueError("projection roles and data column names must be unique")
    limit = operator.index(max_sweeps)
    if not 0 < limit <= np.iinfo(np.uintp).max:
        raise ValueError("invalid projection iteration limit")
    eligible = np.ones(len(data), dtype=bool)
    for name in roles:
        eligible &= data[name].notna().to_numpy(dtype=bool)
    positions = np.flatnonzero(eligible)
    n = len(positions)
    if not n:
        raise ValueError("no complete observations for within projection")
    take = slice(None) if n == len(data) else positions

    matrix = np.empty((len(columns), n))
    for j, name in enumerate(columns):
        series = data[name]
        if not (is_float_dtype(series.dtype) or is_integer_dtype(series.dtype)):
            raise ValueError("within projection requires real numeric value columns")
        matrix[j] = series.iloc[take].to_numpy(dtype=np.float64)

    def groups(name):
        labels = data[name].iloc[take]
        if is_float_dtype(labels.dtype) and not np.isfinite(labels.to_numpy(dtype=float)).all():
            raise ValueError("nonfinite group label")
        ids, levels = pd.factorize(labels, sort=False)
        return np.ascontiguousarray(ids, dtype=np.uintp), len(levels)

    unit_codes, units = groups(entity)
    time_codes, periods = groups(time)
    steps = np.empty(len(columns), dtype=np.uintp)
    codes = ctypes.POINTER(ctypes.c_size_t)
    status = library().arboris_estimation_two_way_within(
        n, len(columns), units, periods, limit, unit_codes.ctypes.data_as(codes),
        time_codes.ctypes.data_as(codes), matrix.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        steps.ctypes.data_as(codes))
    if status == 1:
        raise ValueError("invalid dimensions, group codes, or nonfinite projection input")
    if status == 4:
        raise ArithmeticError("two-way within projection did not converge")
    if status:
        raise ArithmeticError("nonfinite within projection")
    result = pd.DataFrame(matrix.T, columns=columns, index=data.index[take], copy=False)
    return WithinProjection(result, positions, tuple(map(int, steps)))
