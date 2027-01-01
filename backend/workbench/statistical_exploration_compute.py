"""Typed, source-bound statistical exploration contracts. (compute)."""

from __future__ import annotations

import math
from typing import Any, Mapping
import numpy as np
import pandas as pd
from .data_operations.common import condition_value, exact_integer_total
from .data_v2 import (
    all_nonnegative_integers, borrow_design_columns, complete_case_count, complete_cases, missing_count,
    check_order, numeric_membership, numeric_ordered_page, threshold_flags, value_membership, weighted_frequencies,
)
from .profiling import centered, correlation_matrix, integer_summary, original_level, spans_integer_precision, summary_mean
from .statistical_exploration_spec import (
    ExplorationSpec,
    FilterSpec,
    derived_definition,
    exploration_columns,
    REPORTED_PERCENTILES,
    SCHEMA_VERSION,
    STATA_QUANTILE_METHOD,
    StatisticalExplorationValidationError,
)


def execute_exploration(frame: Any, spec: ExplorationSpec) -> dict[str, Any]:
    """Execute one typed operation over an in-memory source frame."""
    _validate_frame(frame)
    spec.validate_policy()
    frame = exploration_input_frame(frame, spec)
    result = _execute_selection(frame, spec, _filter_mask(frame, spec.filters))
    if "frequency_weight" in spec.options:
        if "groups" in result:
            for group in result["groups"]:
                _weight_scope(group, "filtered_group" if spec.filters else "group")
        else:
            _weight_scope(result, "filtered_rows" if spec.filters else "source")
    elif spec.operation == "tabulate" and "groups" in result and spec.options.get("group_values") is None:
        total = result["filtered_row_count"]
        if total > 0 and sum(g["filtered_row_count"] for g in result["groups"]) == total:
            for group in result["groups"]:
                group["share_of_filtered_rows"] = group["filtered_row_count"] / total
    return result


def exploration_input_frame(frame: pd.DataFrame, spec: ExplorationSpec) -> pd.DataFrame:
    """Borrow read-only inputs before applying the first row mask or group selection."""
    if not spec.filters and spec.options.get("group_by") is None:
        return frame
    if not spec.selected_columns and spec.operation not in {"scatter", "derive_boolean"}:
        return frame
    names = exploration_columns(spec.selected_columns, spec.filters, spec.options)
    if (len(names) >= len(frame.columns) or frame.columns.nlevels != 1 or not frame.columns.is_unique
            or any(name not in frame.columns for name in names)):
        return frame
    projected = borrow_design_columns(frame, names)
    projected.attrs.update(frame.attrs)
    return projected


def _execute_selection(frame: pd.DataFrame, spec: ExplorationSpec, mask: pd.Series | None) -> dict[str, Any]:
    base = {
        "schema_version": SCHEMA_VERSION,
        **spec.numerical_fields,
        "operation": spec.operation,
        "filters": [item.to_dict() for item in spec.filters],
        "source_row_count": int(len(frame)),
    }

    # Grouping is a property of the request, not of one operation. Handling it
    # only inside `summarize` meant `summarize_detail` with group_by silently
    # returned ONE pooled summary: a complete-looking result that answered a
    # different question than the one asked. Dispatch it once, for every
    # operation that can express it, and refuse it where it cannot.
    group_by = spec.options.get("group_by")
    if group_by is not None:
        groups = _summarize_groups(
            frame,
            spec,
            mask=mask,
            group_by=group_by,
            group_values=spec.options.get("group_values"),
        )
        return {
            **base,
            "filtered_row_count": len(frame) if mask is None else int(mask.sum()),
            "group_by": _require_column(frame, group_by),
            "groups": groups,
            # Group values are typed by hand.  A mistyped year matches no
            # row and otherwise produces a plausible-looking, entirely
            # empty group that reads as a real result.
            "empty_group_values": [
                group["value"] for group in groups if group["filtered_row_count"] == 0
            ],
        }

    filtered = frame if mask is None else frame.loc[mask]
    del mask
    base["filtered_row_count"] = len(filtered)
    base["missing_policy"] = spec.missing_policy
    if spec.operation == "summarize":
        numeric, skipped = _split_numeric(filtered, spec.selected_columns)
        return {
            **base,
            "variables": _summary_variables(filtered, tuple(numeric), spec.numerical_version),
            **({"non_numeric_columns": skipped} if skipped else {}),
        }

    if spec.operation == "summarize_detail":
        numeric, skipped = _split_numeric(filtered, spec.selected_columns)
        return {
            **base,
            "quantile_method": STATA_QUANTILE_METHOD,
            "variables": _detail_variables(filtered, tuple(numeric), spec.options, spec.numerical_version),
            **({"non_numeric_columns": skipped} if skipped else {}),
        }

    if spec.operation == "tabulate":
        weights = None
        total = len(filtered)
        if (column := spec.options.get('frequency_weight')) is not None:
            column = _require_column(frame, column)
            counts = filtered[column]
            if counts.dtype.kind not in "iuf":
                raise StatisticalExplorationValidationError('frequency weights must be finite nonnegative integer counts')
            values = counts.to_numpy(dtype=float, na_value=np.nan)
            if not all_nonnegative_integers(values) or not 0 < values.sum() <= 2 ** 53:
                raise StatisticalExplorationValidationError('frequency weights must be finite nonnegative integer counts with positive total at most 2^53')
            weights = counts.astype('int64')
            total = int(weights.sum())
            if total > 2 ** 53:
                raise StatisticalExplorationValidationError('frequency total exceeds the exact-count limit 2^53')
        result = {**base, **_frequency_tables(filtered, spec.selected_columns, weights, total)}
        if weights is not None:
            result.update(frequency_weight=column, weighted_count=total)
        return result

    if spec.operation == "misstable":
        variables = {}
        for column in _selected_columns(frame, spec.selected_columns):
            missing = missing_count(filtered[column])
            variables[column] = {"missing": missing, "nonmissing": len(filtered) - missing}
        return {**base, "variables": variables}

    if spec.operation == "corr":
        return _correlation_result(base, filtered, spec.selected_columns)

    if spec.operation == "derive_boolean":
        return {
            **base,
            "derived": _derived_boolean_result(filtered, spec),
        }

    if spec.operation == "scatter":
        x_column, y_column = _scatter_columns(frame, spec)
        plotted_rows = complete_case_count([
            pd.to_numeric(filtered[column], errors="coerce") for column in (x_column, y_column)
        ])
        return {
            **base,
            "plot": {
                "x_column": x_column,
                "y_column": y_column,
                "plotted_row_count": plotted_rows,
            },
        }

    raise StatisticalExplorationValidationError(
        f"exploration operation is not implemented: {spec.operation}"
    )


def _scatter_columns(frame: pd.DataFrame, spec: ExplorationSpec) -> tuple[str, str]:
    x_column, y_column = spec.options["x_column"], spec.options["y_column"]
    for column in (x_column, y_column):
        _require_column(frame, column)
        if not pd.api.types.is_numeric_dtype(frame[column]):
            raise StatisticalExplorationValidationError(
                f"scatter column must be numeric: {column}"
            )
    return x_column, y_column


def _validate_frame(frame: Any) -> None:
    if not isinstance(frame, pd.DataFrame):
        raise StatisticalExplorationValidationError("source frame must be a pandas DataFrame")


def _require_column(frame: pd.DataFrame, column: Any) -> str:
    if not isinstance(column, str) or column not in frame.columns:
        raise StatisticalExplorationValidationError(
            f"source column was not found: {column}"
        )
    return column


def _selected_columns(frame: pd.DataFrame, selected: tuple[str, ...]) -> list[str]:
    columns = list(selected) if selected else list(frame.columns)
    for column in columns:
        _require_column(frame, column)
    return columns


def _split_numeric(frame: pd.DataFrame, selected: tuple[str, ...]) -> tuple[list[str], list[str]]:
    """Numeric columns to summarise, and the others, reported rather than refused.

    A mean of a text column does not exist; like Stata's summarize, such a
    column is left out -- but named in the result, and a request with no
    numeric column at all is refused with where to go instead.
    """

    columns = _selected_columns(frame, selected)
    numeric = [
        column for column in columns
        if pd.api.types.is_numeric_dtype(frame[column]) and not pd.api.types.is_bool_dtype(frame[column])
    ]
    skipped = [column for column in columns if column not in numeric]
    if not numeric:
        raise StatisticalExplorationValidationError(
            "no numeric columns to summarize ("
            + ", ".join(skipped)
            + "); use tabulate for frequency tables of categorical variables"
        )
    return numeric, skipped


MAX_TABULATE_VALUES = 100


def _weight_scope(result, scope):
    result["weighted_count_scope"] = scope
    unit = "weighted_count and percentages cover represented individuals in the " + scope.replace("_", " ")
    if scope != "source":
        unit += " only. For the source denominator, tabulate the same weight without filters or grouping"
    result["observation_unit"] = unit + ". Row counts measure stored rows."


def _frequency_tables(frame: pd.DataFrame, selected: tuple[str, ...], weights: pd.Series | None, total: int) -> dict[str, Any]:
    """Frequencies per value (SPSS FREQUENCIES / Stata tabulate), any column type."""

    columns = _selected_columns(frame, selected)
    variables: dict[str, dict[str, Any]] = {}
    rows: list[dict[str, Any]] = []
    for column in columns:
        series = frame[column]
        if weights is None:
            valid = series.dropna()
            counts = valid.value_counts(sort=True)
            valid_count = len(valid)
            shown, distinct = counts.head(MAX_TABULATE_VALUES), len(counts)
        else:
            shown, distinct, valid_count = weighted_frequencies(series, weights, MAX_TABULATE_VALUES)
        missing_count = total - valid_count
        variables[column] = {
            "obs": int(total),
            "valid": int(valid_count),
            "missing": int(missing_count),
            "distinct": distinct,
            "truncated": distinct > MAX_TABULATE_VALUES,
        }
        for value, count in shown.items():
            rows.append(
                {
                    "variable": column,
                    "value": value.item() if hasattr(value, "item") else value,
                    "count": int(count),
                    "percent": _safe_number(100.0 * count / total) if total else None,
                    "valid_percent": _safe_number(100.0 * count / valid_count) if valid_count else None,
                }
            )
        if variables[column]["missing"]:
            rows.append(
                {
                    "variable": column,
                    "value": None,
                    "count": variables[column]["missing"],
                    "percent": _safe_number(100.0 * variables[column]["missing"] / total),
                    "valid_percent": None,
                }
            )
    return {"variables": variables, "rows": rows}


def _numeric_columns(frame: pd.DataFrame, selected: tuple[str, ...]) -> list[str]:
    columns = _selected_columns(frame, selected)
    invalid = [column for column in columns if not pd.api.types.is_numeric_dtype(frame[column])]
    if invalid:
        raise StatisticalExplorationValidationError(
            "statistical operation requires numeric columns: " + ", ".join(invalid)
        )
    return columns


def _apply_filters(frame: pd.DataFrame, filters: tuple[FilterSpec, ...]) -> pd.DataFrame:
    mask = _filter_mask(frame, filters)
    return frame if mask is None else frame.loc[mask]


def _filter_mask(frame: pd.DataFrame, filters: tuple[FilterSpec, ...], initial: pd.Series | None = None):
    if not filters:
        return initial
    mask = pd.Series(True, index=frame.index) if initial is None else initial.copy()
    for item in filters:
        column = _require_column(frame, item.column)
        series = frame[column]
        _validate_filter_value(series, item)
        try:
            value = condition_value(series, item.value, exact=item.predicate_version >= 2)
        except ValueError as exc:
            raise StatisticalExplorationValidationError(str(exc)) from exc
        if item.operator in {"eq", "neq", "in", "not_in"}:
            targets = value if item.operator in {"in", "not_in"} else [value]
            matched = numeric_membership(series, targets, exclude=item.operator in {"neq", "not_in"},
                                         report_absent=False)
            if matched is not None:
                mask &= matched[0]
                del matched
                continue
        try:
            if item.operator in {"lt", "lte", "gt", "gte", "between"}:
                check_order(series, value if item.operator == "between" else [value])
            if item.operator == "eq":
                current = series.eq(value)
            elif item.operator == "neq":
                current = series.ne(value)
            elif item.operator == "lt":
                current = series.lt(value)
            elif item.operator == "lte":
                current = series.le(value)
            elif item.operator == "gt":
                current = series.gt(value)
            elif item.operator == "gte":
                current = series.ge(value)
            elif item.operator == "between":
                current = series.ge(value[0]) & series.le(value[1])
            else:
                current = value_membership(series, value, exclude=item.operator == "not_in")[0]
        except (TypeError, ValueError) as exc:
            raise StatisticalExplorationValidationError(
                f"filter value is incompatible with column {item.column}: {exc}"
            ) from exc
        mask &= series.notna() & current.fillna(False)
    return mask


def _validate_filter_value(series: pd.Series, item: FilterSpec) -> None:
    if not pd.api.types.is_bool_dtype(series):
        return
    values = item.value if item.operator in {"in", "not_in", "between"} else [item.value]
    if not isinstance(values, (list, tuple)) or any(
        not isinstance(value, bool) and type(value).__name__ != "bool_" for value in values
    ):
        raise StatisticalExplorationValidationError(
            f"boolean filter requires boolean value: {item.column}"
        )


def _safe_number(value: Any) -> int | float | None:
    if value is None or pd.isna(value):
        return None
    converted = value.item() if hasattr(value, "item") else value
    if isinstance(converted, bool):
        return int(converted)
    if isinstance(converted, int):
        return int(converted)
    if isinstance(converted, float):
        return float(converted)
    return float(converted)


def _summary_variables(frame: pd.DataFrame, selected: tuple[str, ...], version=2) -> dict[str, dict[str, Any]]:
    columns = _numeric_columns(frame, selected)
    return {column: _summary_of_complete(frame[column].dropna(), version) for column in columns}


def _summary_of_complete(series: pd.Series, version=2, stable=None) -> dict[str, Any]:
    if stable is None:
        if version >= 2 and spans_integer_precision(series):
            return integer_summary(series)
        stable = centered(series)[0] if version >= 2 else series
    return {
        "obs": int(series.size),
        "mean": summary_mean(series) if version >= 2 else _safe_number(series.mean()),
        "std_dev": _safe_number(stable.std(ddof=1)),
        "min": _safe_number(series.min()),
        "max": _safe_number(series.max()),
    }


def _sorted_floats(series: pd.Series) -> np.ndarray | list[float]:
    """The column's nonmissing values as floats in ``sorted()`` order.

    ``summarize, detail`` sorted the whole column as Python floats once per
    percentile: 27 sorts of 1,000,000 values, 3 of 3.2 s. A stable NumPy sort
    uses the same ``<`` and keeps equal values in input order, so the sequence
    is the same, -0.0 and 0.0 included. Other dtypes and NaN keep the old sort.
    """
    complete = series.dropna()
    if getattr(complete.dtype, "kind", None) not in ("b", "i", "u", "f"):
        return sorted(float(value) for value in complete.tolist())
    values = complete.to_numpy(dtype=float)
    if np.isnan(values).any():
        return sorted(float(value) for value in complete.tolist())
    negative_zero = bool(np.any((values == 0.0) & np.signbit(values)))
    return np.sort(values, kind="stable" if negative_zero else "quicksort")


def _percentile_ranks(size: int, percentile: float) -> tuple[int, int]:
    if percentile <= 0:
        return 0, 0
    if percentile >= 100:
        return size - 1, size - 1
    position = size * float(percentile) / 100.0
    if math.isclose(position, round(position), rel_tol=0.0, abs_tol=1e-12):
        index = int(round(position))
        if not 0 < index < size:
            endpoint = 0 if index == 0 else 100
            raise StatisticalExplorationValidationError(
                f"Percentile {percentile!r} rounds to an out-of-sample adjacent rank for {size} observations. "
                f"Use percentile {endpoint} for the endpoint or a percentile farther inside the sample."
            )
        return index - 1, index
    index = math.ceil(position) - 1
    return index, index


def _rank_value(values, first: int, last: int) -> float:
    left = float(values[first])
    return left if first == last else (left + float(values[last])) / 2.0


def _stata_percentile(series: pd.Series, percentile: float) -> float | None:
    if isinstance(series.dtype, np.dtype) and series.dtype.kind in "iuf" and series.dtype.itemsize == 8:
        size = len(series) - missing_count(series)
        if not size:
            return None
        first, last = _percentile_ranks(size, percentile)
        if 0 <= first <= last < size:
            rows = numeric_ordered_page(series, offset=first, limit=last - first + 1, descending=False)
            if rows is not None:
                return _rank_value(series.to_numpy(copy=False)[rows], 0, last - first)
    return _percentile_of_sorted(_sorted_floats(series), percentile)


def _percentile_of_sorted(values: np.ndarray | list[float], percentile: float) -> float | None:
    if len(values) == 0:
        return None
    return _rank_value(values, *_percentile_ranks(len(values), percentile))


def _rank_level(value, origin):
    return original_level(_safe_number(value), origin)


def _integer_order(source, percentiles, *, engine="v1", extremes=0):
    n = len(source)
    if engine == "v2":
        from .stats_v2 import type2_percentiles

        positions = type2_percentiles(np.arange(n, dtype=float), percentiles)
        pairs = [(math.floor(i), math.ceil(i)) for i in positions]
    else:
        pairs = [_percentile_ranks(n, p) for p in percentiles]
    ends = min(extremes, n)
    ranks = sorted({i for pair in pairs for i in pair} | set(range(ends)) | set(range(n-ends, n)))
    values = np.partition(source.to_numpy(dtype=source.dtype.kind + "8"), ranks)
    result = []
    for lo, hi in pairs:
        whole, half = divmod(int(values[lo])+int(values[hi]), 2)
        result.append(original_level(half/2, whole))
    return result, values[:ends].tolist(), values[n-ends:].tolist()


def _rank_levels(source, origin, percentiles, computed):
    levels = [_rank_level(value, origin) for value in computed]
    if isinstance(origin, int):
        indices = [i for i, value in enumerate(computed) if value is not None and abs(value) >= 2**52]
        if indices:
            exact, _, _ = _integer_order(source, [percentiles[i] for i in indices])
            for i, value in zip(indices, exact):
                levels[i] = value
    return levels


def _detail_variables(
    frame: pd.DataFrame,
    selected: tuple[str, ...],
    options: Mapping[str, Any] | None = None,
    numerical_version: int = 2,
) -> dict[str, dict[str, Any]]:
    columns = _numeric_columns(frame, selected)
    percentiles = REPORTED_PERCENTILES
    details: dict[str, dict[str, Any]] = {}
    for column in columns:
        complete = frame[column].dropna()
        version = (options or {}).get("percentile_engine_version", "v1")
        if numerical_version >= 2 and spans_integer_precision(complete):
            levels, smallest, largest = _integer_order(complete, percentiles, engine=version, extremes=4)
            details[column] = {
                **integer_summary(complete, detail=True), "smallest": smallest, "largest": largest,
                "quantile_method": STATA_QUANTILE_METHOD,
                "percentiles": {f"p{p}": value for p, value in zip(percentiles, levels)},
                **({"percentile_engine_version": version} if version == "v2" else {}),
            }
            continue
        stable, origin = centered(complete) if numerical_version >= 2 else (complete, None)
        summary = _summary_of_complete(complete, numerical_version, stable)
        series = stable.astype(float)
        ordered = None
        if version == "v2":
            from .stats_v2 import type2_percentiles
            computed = type2_percentiles(stable, percentiles) if len(complete) else [None] * len(percentiles)
        else:
            ordered = _sorted_floats(series)
            computed = [_percentile_of_sorted(ordered, percentile) for percentile in percentiles]
        levels = _rank_levels(complete, origin, percentiles, computed)
        percentile_values = {f"p{p}": value for p, value in zip(percentiles, levels)}
        smallest = series.nsmallest(4).tolist() if ordered is None or 0.0 in ordered[:4] else list(ordered[:4])
        largest = series.nlargest(4).sort_values().tolist() if ordered is None or 0.0 in ordered[-4:] else list(ordered[-4:])
        del ordered
        moments = _stata_moments(series)
        if numerical_version >= 2 and len(complete):
            moments["sum"] = (exact_integer_total(complete) if complete.dtype.kind in "iu"
                              else _safe_number(complete.sum()))
        details[column] = {
            **summary,
            **moments,
            "smallest": [_rank_level(value, origin) for value in smallest],
            "largest": [_rank_level(value, origin) for value in largest],
            "quantile_method": STATA_QUANTILE_METHOD,
            "percentiles": percentile_values,
            **({"percentile_engine_version": version} if version == "v2" else {}),
        }
    return details


def _stata_moments(series: pd.Series) -> dict[str, Any]:
    """Variance, sum, skewness and kurtosis as ``summarize, detail`` reports them.

    Skewness and kurtosis use population moments (m3/m2^1.5 and m4/m2^2, not
    bias-corrected), so a normal variable has kurtosis near 3, as in Stata.
    """

    n = int(series.size)
    if n == 0:
        return {"variance": None, "sum": None, "skewness": None, "kurtosis": None}
    deviations = series - series.mean()
    m2 = float((deviations**2).mean())
    return {
        "variance": _safe_number(series.var(ddof=1)) if n > 1 else None,
        "sum": _safe_number(exact_integer_total(series) if pd.api.types.is_integer_dtype(series) else series.sum()),
        "skewness": _safe_number(float((deviations**3).mean()) / m2**1.5) if m2 > 0 else None,
        "kurtosis": _safe_number(float((deviations**4).mean()) / m2**2) if m2 > 0 else None,
    }


def _summarize_groups(
    frame: pd.DataFrame,
    spec: ExplorationSpec,
    *,
    mask: pd.Series | None,
    group_by: Any,
    group_values: Any,
) -> list[dict[str, Any]]:
    if group_values is None:
        # "Group by year" means every year the column has, and a missing year is
        # a group of its own: the by-group combinator plans them (sorted, the
        # missing group last, at most 50), so every capability groups alike.
        from .combinators.by_group import ByGroupRefusal, group_selections

        column = _require_column(frame, group_by)
        try:
            planned = group_selections(frame, column)
        except ByGroupRefusal as refusal:
            raise StatisticalExplorationValidationError(refusal.message) from refusal
        base_spec = ExplorationSpec(
            operation=spec.operation,
            numerical_version=spec.numerical_version,
            predicate_version=spec.predicate_version,
            selected_columns=spec.selected_columns,
            filters=spec.filters,
            options={key: item for key, item in spec.options.items() if key not in {"group_by", "group_values"}},
        )
        groups = []
        rowwise = all(item.operator in {"in", "not_in"} or pd.api.types.is_scalar(item.value)
                      for item in spec.filters)
        for key, value, selection in planned:
            if mask is not None and rowwise:
                result = _execute_selection(frame.iloc[selection], base_spec, mask.iloc[selection])
            else:
                result = execute_exploration(frame.iloc[selection], base_spec)
            carried = {
                key: item
                for key, item in result.items()
                if key not in {"schema_version", "operation", "source_row_count"}
            }
            groups.append({"value": value if value is not None else key,
                           **({"missing_group": True} if value is None else {}), **carried})
        return groups
    if not isinstance(group_values, (list, tuple)) or not group_values:
        raise StatisticalExplorationValidationError(
            "group_values must be a non-empty list when group_by is set"
        )
    groups: list[dict[str, Any]] = []
    for value in group_values:
        group_filter = FilterSpec(column=group_by, operator="eq", value=value, predicate_version=spec.predicate_version)
        group_spec = ExplorationSpec(
            # Each group runs the operation that was actually asked for. Pinning
            # this to "summarize" silently downgraded a grouped summarize_detail.
            operation=spec.operation,
            numerical_version=spec.numerical_version,
            predicate_version=spec.predicate_version,
            selected_columns=spec.selected_columns,
            filters=(*spec.filters, group_filter),
            options={key: item for key, item in spec.options.items() if key not in {"group_by", "group_values"}},
        )
        selected = _filter_mask(frame, (group_filter,), initial=mask)
        result = _execute_selection(frame, group_spec, selected)
        # Carry the whole per-group result through: summarize_detail adds
        # percentiles and quantile_method, misstable reports different counts.
        # Naming the keys here would drop whatever a groupable operation adds.
        carried = {
            key: item
            for key, item in result.items()
            if key not in {"schema_version", "operation", "source_row_count"}
        }
        groups.append({"value": value, **carried})
    return groups


def _correlation_result(
    base: dict[str, Any],
    frame: pd.DataFrame,
    selected: tuple[str, ...],
) -> dict[str, Any]:
    columns = _numeric_columns(frame, selected)
    complete = complete_cases(frame, columns)
    matrix = correlation_matrix(complete, correct=base.get("numerical_version", 1) >= 2, strict=True).to_numpy().tolist()
    safe_matrix = [[_safe_number(value) for value in row] for row in matrix]
    correlation_n = int(len(complete))
    # The matrix stays authoritative, but a nested array carries no names: a
    # reader asking "which variable correlates most with spending" cannot align
    # an unlabelled row index against a separate column list.  ``pairs`` is the
    # labelled projection every presentation surface renders.
    pairs = [
        {
            "a": columns[i],
            "b": columns[j],
            "r": safe_matrix[i][j],
            "n": correlation_n,
        }
        for i in range(len(columns))
        for j in range(i + 1, len(columns))
    ]
    return {
        **base,
        "variables": columns,
        "correlation_n": correlation_n,
        "matrix": safe_matrix,
        "pairs": pairs,
    }


def _derived_boolean_series(
    frame: pd.DataFrame,
    spec: ExplorationSpec,
) -> tuple[pd.Series, dict[str, Any]]:
    source_column, percentile, comparison, output_name = derived_definition(spec.options, spec.selected_columns)
    _require_column(frame, source_column)
    if not pd.api.types.is_numeric_dtype(frame[source_column]):
        raise StatisticalExplorationValidationError(
            f"derive_boolean source column must be numeric: {source_column}"
        )
    source = frame[source_column]
    if spec.numerical_version >= 2 and spans_integer_precision(source):
        (threshold,), _, _ = _integer_order(source.dropna(), [percentile])
    else:
        stable, origin = centered(source) if spec.numerical_version >= 2 else (source, None)
        threshold_value = _stata_percentile(stable, percentile)
        if threshold_value is None:
            raise StatisticalExplorationValidationError(
                f"derive_boolean source column has no nonmissing values: {source_column}"
            )
        threshold, = _rank_levels(source.dropna() if isinstance(origin, int) else source, origin, [percentile], [threshold_value])
    derived, counts = threshold_flags(source, threshold, at_least=comparison == "gte")
    definition = {
        "source_column": source_column,
        "percentile": percentile,
        "comparison": comparison,
        "output_name": output_name,
        "threshold": threshold,
        "quantile_method": STATA_QUANTILE_METHOD,
        "counts": counts,
        "preview": [None if pd.isna(value) else bool(value) for value in derived.iloc[:20]],
    }
    return derived, definition


def _derived_boolean_result(frame: pd.DataFrame, spec: ExplorationSpec) -> dict[str, Any]:
    _derived, definition = _derived_boolean_series(frame, spec)
    return definition
