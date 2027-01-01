from __future__ import annotations

from decimal import Decimal, localcontext
from math import comb, sqrt
from typing import Any

import numpy as np
import pandas as pd

from .contracts.model.result_versions import fit_policy
from .econometrics.fit_support import ContrastError, linear_origins, relative_frame


def _json_safe_float(value: Any) -> float | None:
    if pd.isna(value):
        return None
    return float(value)


def centered(series, *, strict=True):
    """Subtract a shared offset while integer identities are still exact."""
    frame = series.to_frame()
    name = frame.columns[0]
    origins = linear_origins(frame, [name], exact_limit=2**52)
    if not origins:
        return series, None
    try:
        return relative_frame(frame, origins)[name], origins[name]
    except ContrastError:
        if strict:
            raise
        return pd.Series(np.nan, index=series.index, name=series.name), None


def trend_coordinates(frame, time, columns):
    origins = linear_origins(frame, [time, *columns], exact_limit=2**52)
    return relative_frame(frame, origins), origins


def original_level(value, origin):
    if origin is None or value is None:
        return value
    if not isinstance(origin, int):
        return float(value) + origin
    if float(value).is_integer():
        return int(value) + origin
    with localcontext() as context:
        context.prec = 36
        exact = Decimal(origin) + Decimal(str(value))
        return float(exact) if exact == float(exact) else format(exact, "f")


def spans_integer_precision(series):
    if series.dtype.kind not in "iu" or series.dtype.itemsize < 8 or len(series) < 2:
        return False
    low = series.min()
    return not pd.isna(low) and int(series.max()) - int(low) > 2**54


def _power_sums(series, degree):
    """Aggregate two 32-bit limbs natively. Recombine only the scalar sums in arbitrary precision."""
    import pyarrow as pa
    import pyarrow.compute as pc

    sums = [0] * degree
    for start in range(0, len(series), 32768):
        kind = series.dtype.kind
        values = series.iloc[start:start+32768].to_numpy(dtype=kind+"8")
        high = pc.cast(pa.array((values >> 32).astype(kind+"4")), pa.decimal256(10, 0))
        low = pc.cast(pa.array(values.astype("uint32")), pa.decimal256(10, 0))
        products = [low, high]
        for k in range(1, degree+1):
            if k > 1:
                products = [pc.multiply(low, products[0]), *(pc.multiply(high, term) for term in products)]
            sums[k-1] += sum((comb(k, j)*int(pc.sum(term).as_py())) << (32*j) for j, term in enumerate(products))
    return sums


def integer_summary(series, *, detail=False):
    """Moments of complete data whose span cannot be represented by one centered double column."""
    n = len(series)
    total, squares, *higher = _power_sums(series, 4 if detail else 2)
    second = n*squares - total**2
    variance = second / (n*(n-1))
    summary = dict(obs=n, mean=summary_mean(series, total=total), std_dev=sqrt(variance),
                   min=int(series.min()), max=int(series.max()))
    if detail:
        cubes, fourths = higher
        third = n**2*cubes - 3*n*total*squares + 2*total**3
        fourth = n**3*fourths - 4*n**2*total*cubes + 6*n*total**2*squares - 3*total**4
        summary.update(variance=variance, sum=total, skewness=third/sqrt(second**3), kurtosis=fourth/second**2)
    return summary


def summary_mean(series, *, total=None):
    if not len(series):
        return None
    if series.dtype.kind in "iu":
        from .data_operations.common import exact_integer_total

        if total is None:
            total = exact_integer_total(series)
        if abs(total) > 2**53 or spans_integer_precision(series):
            whole, fraction = divmod(total, len(series))
            if not fraction:
                return whole
            if abs(whole) >= 2**52:
                with localcontext() as context:
                    context.prec = 36
                    return format(Decimal(total) / len(series), "f")
            return total / len(series)
    return _json_safe_float(series.mean())


def correlation_matrix(frame, *, correct=None, strict=False, unavailable=None):
    if correct is None:
        correct = fit_policy() >= 7
    if correct:
        frame = frame.copy(deep=False)
        for column in frame.columns:
            values = frame[column]
            if isinstance(values, pd.Series) and values.dtype.kind in "iuf":
                stable, origin = centered(values, strict=strict)
                if stable is not values:
                    frame[column] = stable
                    if origin is None and unavailable is not None:
                        unavailable[column] = (
                            f"Correlation unavailable. Rebase {column} in exact units to preserve its differences.")
    return frame.corr(numeric_only=True)


def numeric_summary(series: pd.Series) -> dict[str, Any]:
    numeric = pd.to_numeric(series, errors="coerce")
    complete = numeric.dropna()
    if fit_policy() >= 7 and len(complete):
        if spans_integer_precision(complete):
            row = integer_summary(complete, detail=True)
            n = row["obs"]
            return dict(mean=row["mean"], std=row["std_dev"], min=row["min"],
                        skewness=row["skewness"]*sqrt(n*(n-1))/(n-2) if n > 2 else None)
        stable, origin = centered(complete, strict=False)
        if stable is not complete:
            values = stable.astype("float64")
            result = {"mean": summary_mean(complete), "std": _json_safe_float(values.std()),
                      "min": int(complete.min()) if complete.dtype.kind in "iu" else float(complete.min()),
                      "skewness": _json_safe_float(values.skew())}
            if origin is None:
                result["unavailable_reason"] = (
                    f"Check the range of {series.name}. Rebase it to calculate reliable differences.")
            return result
    non_missing = complete.astype("float64")
    if non_missing.empty:
        return {"mean": None, "std": None, "min": None, "skewness": None}
    return {
        "mean": _json_safe_float(non_missing.mean()),
        "std": _json_safe_float(non_missing.std()),
        "min": _json_safe_float(non_missing.min()),
        "skewness": _json_safe_float(non_missing.skew()),
    }


def _json_safe_correlations(numeric: pd.DataFrame, columns) -> dict[str, dict[str, float | None]]:
    unavailable = {}
    correlations = correlation_matrix(numeric, unavailable=unavailable).to_dict()
    for name, reason in unavailable.items():
        columns[str(name)]["unavailable_reason"] = reason
    return {
        str(row): {
            str(column): _json_safe_float(value)
            for column, value in row_values.items()
        }
        for row, row_values in correlations.items()
    }


def profile_frame(frame: pd.DataFrame) -> dict[str, Any]:
    columns: dict[str, Any] = {}
    for name in frame.columns:
        series = frame[name]
        row_count = len(series)
        unique_count = int(series.nunique(dropna=True))
        columns[str(name)] = {
            "dtype": str(series.dtype),
            "missing_rate": 0.0 if row_count == 0 else float(series.isna().mean()),
            "unique_count": unique_count,
            "unique_ratio": float(unique_count / max(row_count, 1)),
        }
        if pd.api.types.is_numeric_dtype(series):
            columns[str(name)].update(numeric_summary(series))
    numeric = frame.select_dtypes(include="number")
    correlations = _json_safe_correlations(numeric, columns) if len(numeric.columns) else {}
    return {
        "row_count": int(len(frame)),
        "column_count": int(len(frame.columns)),
        "columns": columns,
        "correlations": correlations,
    }
