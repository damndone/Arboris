"""User-declared missing-value codes (SPSS "Missing Values", Stata extended missing).

A declaration maps a column to codes that mean "no valid answer": discrete
values (``-99``, ``"NA"``) and closed numeric ranges (``{"low": 900, "high":
999}``). Declared codes are turned into real missing values when the data enters
a run, before profiling, cleaning or any model sees them; the conversion counts
are recorded so the report can say exactly what was treated as missing.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

import numpy as np
import pandas as pd

from .column_types import EXACT_INTEGERS, version_in_force

FIELD = "user_missing_values"
MAX_CODES_PER_COLUMN = 64

Code = int | float | str | dict[str, float]


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _finite(value: object) -> bool:
    try:
        return _is_number(value) and math.isfinite(float(value))
    except OverflowError:
        return False


def _normalize_code(column: str, code: object) -> Code:
    if isinstance(code, str):
        if not code:
            raise ValueError(f"{FIELD}.{column} codes must not be empty strings")
        return code
    if _is_number(code):
        if not _finite(code):
            raise ValueError(f"{FIELD}.{column} codes must be finite numbers")
        return code  # type: ignore[return-value]
    if isinstance(code, Mapping):
        if set(code) != {"low", "high"}:
            raise ValueError(f"{FIELD}.{column} ranges must have exactly low and high")
        low, high = code["low"], code["high"]
        if not (_finite(low) and _finite(high)):
            raise ValueError(f"{FIELD}.{column} range bounds must be finite numbers")
        if low > high:
            raise ValueError(f"{FIELD}.{column} range low must not exceed high")
        return {"low": low, "high": high}
    raise ValueError(
        f"{FIELD}.{column} codes must be numbers, strings or {{low, high}} ranges"
    )


def normalize_user_missing(value: object) -> dict[str, list[Code]]:
    """Validate a declaration; raise ValueError naming the field on any defect."""

    if not isinstance(value, Mapping):
        raise ValueError(f"labels.{FIELD} must be an object")
    normalized: dict[str, list[Code]] = {}
    for column, codes in value.items():
        if not isinstance(column, str) or not column:
            raise ValueError(f"labels.{FIELD} must map non-empty column names to codes")
        if not isinstance(codes, list) or not codes:
            raise ValueError(f"labels.{FIELD}.{column} must be a non-empty list")
        if len(codes) > MAX_CODES_PER_COLUMN:
            raise ValueError(
                f"labels.{FIELD}.{column} declares more than {MAX_CODES_PER_COLUMN} codes"
            )
        normalized[column] = [_normalize_code(column, code) for code in codes]
    return normalized


def _decimal(value) -> Decimal:
    try:
        return Decimal(value)
    except (InvalidOperation, TypeError):
        return Decimal("NaN")


def check_missing_edits(form: Mapping, original: Mapping) -> None:
    from .column_types import recorded_version

    if recorded_version({"form": form}) >= EXACT_INTEGERS:
        return
    previous = (original.get("labels") or {}).get(FIELD, {})
    for column, codes in (form.get("labels") or {}).get(FIELD, {}).items():
        if previous.get(column) == codes:
            continue
        for code in codes:
            for value in (code.values() if isinstance(code, dict) else (code,)):
                number = _decimal(value)
                if number.is_finite() and number.copy_abs() >= 2**53:
                    raise ValueError(
                        f"The saved rule can round missing codes in {column!r}. "
                        f"Start a new analysis or choose column type rule {EXACT_INTEGERS}."
                    )


def _numeric_match(series: pd.Series, code: Code) -> pd.Series:
    from .data_v2.rows import closed_interval

    if isinstance(code, dict):
        return closed_interval(series, code["low"], code["high"]).fillna(False)
    if isinstance(code, str):
        number = _decimal(code)
        if not number.is_finite() or not math.isfinite(float(number)) or (number and not float(number)):
            return pd.Series(False, index=series.index)
        if pd.api.types.is_integer_dtype(series) or number.copy_abs() >= 2**53:
            if number != number.to_integral_value():
                return pd.Series(False, index=series.index)
            code = int(number)
        else:
            code = float(number)
    return closed_interval(series, code, code).fillna(False)


def _text_range(series, code):
    low, high = code["low"], code["high"]
    numbers = pd.to_numeric(series, errors="coerce")
    hits = numbers.between(low, high).fillna(False)
    if version_in_force() >= EXACT_INTEGERS and max(abs(low), abs(high)) >= 2**53:
        boundary = numbers.ge(2**53) | numbers.le(-(2**53))
        if boundary.any():
            exact = series[boundary].astype("string").map(_decimal)
            hits.loc[boundary] = exact.between(Decimal(low), Decimal(high)).fillna(False)
    return hits


def _matches(series: pd.Series, code: Code) -> pd.Series:
    numeric = pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series)
    if numeric and version_in_force() >= EXACT_INTEGERS:
        return _numeric_match(series, code)
    if isinstance(code, dict):
        if not numeric:
            return _text_range(series, code)
        return series.between(code["low"], code["high"]).fillna(False)
    if numeric:
        if isinstance(code, str):
            try:
                code = float(code)
            except ValueError:
                return pd.Series(False, index=series.index)
        return series == code
    return series.astype("string") == str(code)


def code_mask(series: pd.Series, codes: list[Code]) -> pd.Series:
    """True where a value matches any of the declared codes."""

    if (len(codes) > 1 or (codes and isinstance(codes[0], dict))) and not any(
        isinstance(code, str) for code in codes
    ):
        from .data_v2 import numeric_interval_codes

        intervals = [(code["low"], code["high"]) if isinstance(code, dict) else (code, code) for code in codes]
        matched = numeric_interval_codes(series, intervals)
        if matched is not None:
            return pd.Series(matched[0], index=series.index, dtype=bool)
    mask = pd.Series(False, index=series.index)
    for code in codes:
        mask |= _matches(series, code)
    return mask


def apply_user_missing(
    frame: pd.DataFrame, declaration: Mapping[str, list[Code]]
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Return a copy with declared codes set to missing, plus a conversion record.

    Refuses a declaration naming a column the data does not have: applied to
    nothing, it would leave the user believing codes were excluded.
    """

    absent = sorted(column for column in declaration if column not in frame.columns)
    if absent:
        raise ValueError(
            f"labels.{FIELD} names column(s) not present in the data: " + ", ".join(absent)
        )
    result = frame.copy()
    columns: dict[str, Any] = {}
    for column, codes in declaration.items():
        mask = code_mask(result[column], codes)
        converted = int(mask.sum())
        if converted:
            source = result[column]
            if isinstance(source.dtype, np.dtype) and source.dtype.kind in "iu" and source.dtype.itemsize == 8:
                from .data_v2 import first_inexact_integer

                position = first_inexact_integer(source, mask)
                if position is not None:
                    raise ValueError(
                        f"Missing codes in {column!r} would round a retained integer at row {position + 1}. "
                        "Import the column as text or a nullable integer to keep exact values."
                    )
            result[column] = source.mask(mask)
        columns[column] = {"codes": list(codes), "converted": converted}
    return result, {"schema_version": 1, "columns": columns}
