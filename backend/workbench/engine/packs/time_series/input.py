"""Strict time-series input preparation with explicit ordering semantics."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Sequence
from typing import Literal

import numpy as np
import pandas as pd

from .errors import TimeSeriesPackError
from workbench.contracts.model.time_series_pack import TIME_ORDER_POLICIES
from workbench.data_v2 import all_finite, complete_case_mask, missing_profile


@dataclass(frozen=True)
class PreparedTimeSeries:
    frame: pd.DataFrame
    time_column: str
    value_columns: tuple[str, ...]
    n_input_rows: int
    n_observations: int
    retained_positions: tuple[int, ...]
    time_order: str
    inferred_frequency: None = None


def _value_columns(
    frame: pd.DataFrame,
    *,
    time_column: str,
    value_columns: Sequence[str],
    time_order: Literal["declared_monotonic", "sort_by_time"],
    missing_policy: str = "complete_case_v1",
) -> list[str]:
    if not isinstance(frame, pd.DataFrame):
        raise TimeSeriesPackError("TIME_SERIES_BAD_INPUT", "frame must be a pandas DataFrame")
    if time_order not in TIME_ORDER_POLICIES:
        raise TimeSeriesPackError("TIME_SERIES_INVALID_OPTION", "time_order is not declared")
    if missing_policy != "complete_case_v1":
        raise TimeSeriesPackError(
            "TIME_SERIES_UNSUPPORTED_MISSING_POLICY",
            "only complete_case_v1 is declared",
        )
    if type(time_column) is not str or not time_column:
        raise TimeSeriesPackError("TIME_SERIES_BAD_INPUT", "time_column must be non-empty")
    if isinstance(value_columns, (str, bytes)):
        raise TimeSeriesPackError("TIME_SERIES_BAD_INPUT", "value_columns must be an array")
    values = list(value_columns)
    if len(values) < 1 or any(type(column) is not str or not column for column in values):
        raise TimeSeriesPackError("TIME_SERIES_BAD_INPUT", "value_columns must be non-empty names")
    if len(set(values)) != len(values) or time_column in values:
        raise TimeSeriesPackError("TIME_SERIES_BAD_INPUT", "time/value columns must be unique")
    missing = [column for column in [time_column, *values] if column not in frame.columns]
    if missing:
        raise TimeSeriesPackError("TIME_SERIES_MISSING_COLUMN", "unknown columns: " + ", ".join(missing))
    for column in values:
        dtype = frame[column].dtype
        if (
            not pd.api.types.is_numeric_dtype(dtype)
            or pd.api.types.is_bool_dtype(dtype)
            or pd.api.types.is_complex_dtype(dtype)
        ):
            raise TimeSeriesPackError(
                "TIME_SERIES_NON_NUMERIC_VALUE", f"value column {column!r} is not real numeric"
            )
    return values


def _numeric_values(selected: pd.Series | pd.DataFrame) -> np.ndarray:
    try:
        numeric_values = selected.to_numpy(dtype=float, na_value=np.nan)
    except (TypeError, ValueError) as exc:
        raise TimeSeriesPackError(
            "TIME_SERIES_NON_NUMERIC_VALUE", "values cannot be represented as real numbers"
        ) from exc
    if not all_finite(numeric_values):
        raise TimeSeriesPackError(
            "TIME_SERIES_NON_FINITE_VALUE", "values contain NaN or infinity after filtering"
        )
    return numeric_values


def _validate_time(time_values: pd.Series) -> None:
    if not (pd.api.types.is_numeric_dtype(time_values.dtype) or pd.api.types.is_datetime64_any_dtype(time_values.dtype)):
        raise TimeSeriesPackError(
            "TIME_SERIES_INVALID_TIME", "time must be numeric or datetime-like"
        )
    if pd.api.types.is_numeric_dtype(time_values.dtype):
        try:
            if not all_finite(time_values.to_numpy(dtype=float)):
                raise TimeSeriesPackError(
                    "TIME_SERIES_NON_FINITE_TIME", "time contains NaN or infinity"
                )
        except (TypeError, ValueError) as exc:
            raise TimeSeriesPackError(
                "TIME_SERIES_INVALID_TIME", "time cannot be represented as numeric values"
            ) from exc


def _validate_order(time_values: pd.Series, time_order: str, *, pending_sort: bool = False) -> None:
    if not (pending_sort or time_values.is_monotonic_increasing) or time_values.duplicated().any():
        message = ("declared_monotonic requires increasing unique time values"
                   if time_order == "declared_monotonic" else "time values must be increasing and unique")
        raise TimeSeriesPackError("TIME_SERIES_ORDER_INVALID", message)
    if len(time_values) < 3:
        raise TimeSeriesPackError(
            "TIME_SERIES_TOO_FEW_OBSERVATIONS", "at least three observations are required"
        )


def validate_time_series_inputs(frame: pd.DataFrame, *, time_column: str, value_columns: Sequence[str],
                                time_order: Literal["declared_monotonic", "sort_by_time"]) -> None:
    """Check the joint sample with a single mask and one response column at a time."""
    values = _value_columns(frame, time_column=time_column, value_columns=value_columns, time_order=time_order)
    counts, excluded = missing_profile(frame, [time_column, *values])
    retained = np.logical_not(excluded, out=excluded) if counts else slice(None)
    times = frame[time_column].iloc[retained]
    if times.empty:
        raise TimeSeriesPackError("TIME_SERIES_NO_COMPLETE_CASES", "no complete observations remain")
    for column in values:
        _numeric_values(frame[column].iloc[retained])
    _validate_time(times)
    _validate_order(times, time_order, pending_sort=time_order == "sort_by_time")


def prepare_time_series(
    frame: pd.DataFrame,
    *,
    time_column: str,
    value_columns: Sequence[str],
    time_order: Literal["declared_monotonic", "sort_by_time"],
    missing_policy: str = "complete_case_v1",
) -> PreparedTimeSeries:
    values = _value_columns(frame, time_column=time_column, value_columns=value_columns, time_order=time_order,
                            missing_policy=missing_policy)
    selected = frame.loc[:, [time_column, *values]]
    mask = complete_case_mask(selected)
    complete = selected.iloc[mask]
    if complete.empty:
        raise TimeSeriesPackError("TIME_SERIES_NO_COMPLETE_CASES", "no complete observations remain")
    numeric_values = _numeric_values(complete.loc[:, values])
    time_values = complete[time_column]
    _validate_time(time_values)
    if time_order == "sort_by_time":
        complete = complete.sort_values(time_column, kind="mergesort", ignore_index=True)
        time_values = complete[time_column]
    _validate_order(time_values, time_order)
    if time_order == "sort_by_time":
        normalized = complete
    else:
        axis = time_values.to_numpy(copy=False) if time_values.dtype in (np.int64, np.float64) else time_values.tolist()
        normalized = pd.DataFrame(
            {time_column: axis} | {column: numeric_values[:, index] for index, column in enumerate(values)}
        )
    return PreparedTimeSeries(
        frame=normalized,
        time_column=time_column,
        value_columns=tuple(values),
        n_input_rows=len(frame),
        n_observations=len(normalized),
        retained_positions=tuple(map(int, np.flatnonzero(mask))),
        time_order=time_order,
    )


__all__ = ["PreparedTimeSeries", "TIME_ORDER_POLICIES", "prepare_time_series"]
