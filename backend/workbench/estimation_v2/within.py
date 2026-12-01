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
    absorbed_columns: tuple[str, ...]
    n_entities: int
    n_periods: int
    n_components: int

    @property
    def absorbed_rank(self) -> int:
        """Rank of the two sets of dummies, including their shared intercept."""
        return self.n_entities + self.n_periods - self.n_components


def project_two_way_frame(data, *, columns, entity, time, max_sweeps=2000):
    """Return projected columns in input row order, retaining singleton levels."""
    return _project_frame(data, columns, entity, time, max_sweeps)


def _project_frame(data, columns, entity, time, max_sweeps, slope_ranges=None):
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

    if slope_ranges is not None:
        # Compare the joint slope design with the original measured units.
        np.ptp(matrix[1:], axis=1, out=slope_ranges)

    def groups(name):
        labels = data[name].iloc[take]
        if is_float_dtype(labels.dtype) and not np.isfinite(labels.to_numpy(dtype=float)).all():
            raise ValueError("nonfinite group label")
        ids, levels = pd.factorize(labels, sort=False)
        return np.ascontiguousarray(ids, dtype=np.uintp), len(levels)

    unit_codes, units = groups(entity)
    time_codes, periods = groups(time)
    codes = ctypes.POINTER(ctypes.c_size_t)
    double = ctypes.POINTER(ctypes.c_double)
    groups_ptr = (unit_codes.ctypes.data_as(codes), time_codes.ctypes.data_as(codes))
    lib = library()

    def project(values):
        k = len(values)
        steps = np.empty(k, dtype=np.uintp)
        flags = np.empty(k, dtype=np.uint8)
        status = lib.arboris_estimation_two_way_within(
            n, k, units, periods, limit, *groups_ptr, values.ctypes.data_as(double),
            steps.ctypes.data_as(codes), flags.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)))
        if status == 1:
            raise ValueError("invalid dimensions, group codes, or nonfinite projection input")
        if status == 4:
            raise ArithmeticError("two-way within projection did not converge")
        if status:
            raise ArithmeticError("nonfinite within projection")
        return steps, flags

    steps, flags = project(matrix)
    for j in np.flatnonzero(flags == 1):
        # Reuse the private column buffer so a failed cycle check or projection
        # cannot overwrite the input frame or expose a partial result.
        matrix[j] = data[columns[j]].iloc[take].to_numpy(dtype=np.float64)
        status = lib.arboris_estimation_within_cycles(
            n, units, periods, *groups_ptr, matrix[j].ctypes.data_as(double))
        if status == 0:
            flags[j] = 2
        elif status == 5:
            extra, residual_flags = project(matrix[j:j + 1])
            if residual_flags[0]:
                raise ArithmeticError(f"uncertain numerical rank for fixed-effect cycle contrasts of {columns[j]}")
            steps[j] += extra[0]
        else:
            raise ArithmeticError(f"uncertain numerical rank after absorbing fixed effects for {columns[j]}")
    result = pd.DataFrame(matrix.T, columns=columns, index=data.index[take], copy=False)
    absorbed = tuple(name for name, flag in zip(columns, flags) if flag == 2)
    components = ctypes.c_size_t()
    status = lib.arboris_estimation_two_way_components(n, units, periods, *groups_ptr, ctypes.byref(components))
    if status:
        raise ValueError("invalid group codes for fixed-effect rank")
    return WithinProjection(result, positions, tuple(map(int, steps)), absorbed, units, periods, components.value)


@dataclass(frozen=True)
class TwoWayHomoskedasticFit:
    names: tuple[str, ...]
    row_positions: np.ndarray
    absorbed_rank: int
    residual_df: int
    coefficients: np.ndarray
    covariance: np.ndarray
    standard_errors: np.ndarray
    confidence_intervals: np.ndarray


def fit_two_way_homoskedastic_frame(data, *, y, regressors, entity, time, max_sweeps=2000):
    """Fit unweighted slopes with iid homoskedastic errors and pointwise 95% Student intervals."""
    from scipy.stats import t

    if isinstance(regressors, str):
        raise ValueError("regressors must be a sequence of column names")
    names = tuple(regressors)
    if not names:
        raise ValueError("at least one slope is required")
    slope_ranges = np.empty(len(names))
    projected = _project_frame(data, (y, *names), entity, time, max_sweeps, slope_ranges)
    n, k = len(projected.row_positions), len(names)
    residual_df = n - projected.absorbed_rank - k
    if residual_df <= 0:
        raise ValueError("insufficient residual degrees of freedom for fixed-effect inference")
    # Projection owns one contiguous vector per column; keep the outcome first.
    matrix = np.ascontiguousarray(projected.within.to_numpy(copy=False).T)
    beta = np.empty(k)
    covariance = np.empty((k, k))
    pointer = ctypes.POINTER(ctypes.c_double)
    status = library().arboris_estimation_within_slopes(
        n, k, projected.absorbed_rank, matrix[0].ctypes.data_as(pointer), matrix[1:].ctypes.data_as(pointer),
        slope_ranges.ctypes.data_as(pointer), beta.ctypes.data_as(pointer), covariance.ctypes.data_as(pointer))
    if status == 2:
        raise ValueError("fixed-effect slope design is rank deficient")
    if status == 6:
        raise ValueError("uncertain joint slope rank at the precision of the original regressors")
    if status:
        raise ArithmeticError("fixed-effect slope covariance could not be computed")
    standard_errors = np.sqrt(covariance.diagonal())
    half_width = t.ppf(0.975, residual_df) * standard_errors
    intervals = np.column_stack((beta - half_width, beta + half_width))
    if not np.isfinite(intervals).all():
        raise ArithmeticError("nonfinite fixed-effect confidence interval")
    return TwoWayHomoskedasticFit(names, projected.row_positions, projected.absorbed_rank, residual_df,
                                  beta, covariance, standard_errors, intervals)
