"""Parameter checks and row helpers shared by data operations."""

from __future__ import annotations

import difflib
from decimal import Decimal
import math
import re
from typing import Any, Mapping
import numpy as np
import pandas as pd
from ..cleaning import holds_codes
from ..data_v2 import check_order, decimal_literal, exact_integers, exact_target, first_inexact_integer, holds_wide_integer, is_wide, numbers_from_text, numeric_interval_labels, numeric_membership, value_membership
from .specs import DataColumnCastValidationError, SUBSET_FILTER_OPERATORS
from ..data_v2.rows import closed_interval, finite_number, recode_label, recode_origins, recode_result, valid_range


def _growth_policy(
    parameters: Mapping[str, Any],
    *,
    parameter_name: str,
    legacy_factor_name: str | None = None,
    default_factor: float = 3.0,
) -> tuple[int | None, float | None]:
    """Resolve an explicit row-growth policy without silently widening limits."""

    raw_policy = parameters.get(parameter_name)
    if raw_policy is None:
        if legacy_factor_name and legacy_factor_name in parameters:
            raw_policy = {"max_growth_factor": parameters[legacy_factor_name]}
        else:
            raw_policy = {"max_growth_factor": default_factor}
    if not isinstance(raw_policy, Mapping):
        raise DataColumnCastValidationError(f"{parameter_name} must be an object")
    unknown = set(raw_policy) - {"max_rows", "max_growth_factor"}
    if unknown:
        raise DataColumnCastValidationError(
            f"{parameter_name} contains unsupported fields: {sorted(unknown)}"
        )
    if not raw_policy:
        raise DataColumnCastValidationError(
            f"{parameter_name} must declare max_rows or max_growth_factor"
        )

    max_rows: int | None = None
    if "max_rows" in raw_policy:
        candidate = raw_policy["max_rows"]
        if isinstance(candidate, bool) or not isinstance(candidate, int) or candidate < 0:
            raise DataColumnCastValidationError(
                f"{parameter_name}.max_rows must be a non-negative integer"
            )
        max_rows = candidate

    max_growth_factor: float | None = None
    if "max_growth_factor" in raw_policy:
        try:
            candidate = float(raw_policy["max_growth_factor"])
        except (TypeError, ValueError) as exc:
            raise DataColumnCastValidationError(
                f"{parameter_name}.max_growth_factor must be finite and positive"
            ) from exc
        if not math.isfinite(candidate) or candidate <= 0:
            raise DataColumnCastValidationError(
                f"{parameter_name}.max_growth_factor must be finite and positive"
            )
        max_growth_factor = candidate
    return max_rows, max_growth_factor


def _enforce_growth_policy(
    row_count: int,
    source_row_count: int,
    *,
    operation_code: str,
    growth_error_code: str | None = None,
    policy: tuple[int | None, float | None],
) -> None:
    max_rows, max_growth_factor = policy
    error_code = growth_error_code or f"{operation_code}_ROW_EXPANSION_BLOCKED"
    if max_rows is not None and row_count > max_rows:
        raise DataColumnCastValidationError(
            f"{error_code}; "
            f"next_step=lower the input rows or raise the explicit max_rows limit"
        )
    if max_growth_factor is not None and row_count > max(1, source_row_count) * max_growth_factor:
        raise DataColumnCastValidationError(
            f"{error_code}; "
            f"next_step=inspect key uniqueness or raise the explicit growth limit"
        )


def _schema_signature(frame: pd.DataFrame) -> tuple[tuple[str, str], ...]:
    return tuple((str(column), str(frame[column].dtype)) for column in frame.columns)


def _reject_unknown_parameters(
    parameters: Mapping[str, Any], allowed: set[str], operation: str
) -> None:
    unknown = set(parameters) - allowed
    if unknown:
        raise DataColumnCastValidationError(
            f"data.{operation} contains unsupported fields: {sorted(unknown)}"
        )


def _require_non_empty_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DataColumnCastValidationError(f"{name} must be a non-empty string")
    return value


def _require_string_list(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or not value or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise DataColumnCastValidationError(f"{name} must be a non-empty list of strings")
    if len(set(value)) != len(value):
        raise DataColumnCastValidationError(f"{name} must not contain duplicates")
    return list(value)


def _require_columns_exist(frame: pd.DataFrame, columns: list[str], name: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise DataColumnCastValidationError(f"{name} columns missing: {missing}")


def _require_nested_keys(
    value: Any,
    *,
    name: str,
    required: set[str],
    optional: set[str] = set(),
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise DataColumnCastValidationError(f"{name} must be an object")
    allowed = required | optional
    unknown = set(value) - allowed
    if unknown:
        raise DataColumnCastValidationError(
            f"{name} contains unsupported fields: {sorted(unknown)}"
        )
    missing = required - set(value)
    if missing:
        raise DataColumnCastValidationError(
            f"{name} is missing required fields: {sorted(missing)}"
        )
    return value


_LETTER = r"[^\W\d_]"
_WORD_JOIN = re.compile(rf"(?<={_LETTER})[\s_\-–]+(?={_LETTER})|(?<={_LETTER})[\s_]+(?=\d)|(?<=\d)[\s_]+(?={_LETTER})")


def _same_letters(value: Any) -> str:
    """A label without its case and word separators; signs, points and other symbols tell values apart."""
    return _WORD_JOIN.sub("", str(value).strip().casefold())


def _refuse_absent_values(series: pd.Series, absent: list[Any], name: str, *, suggest: bool) -> None:
    """Refuse values the column does not hold.

    Without ``suggest`` source values stay local: only one that differs from the value given in case or word separators
    is named, since any other would be new to the caller.
    """
    if not absent:
        return
    levels = series.dropna().astype(str).unique()
    if not suggest:
        written = {_same_letters(value) for value in absent} - {""}
        stored = [level for level in levels if _same_letters(level) in written] if written else []
        hint = f" It is stored as {', '.join(map(repr, stored[:3]))}." if stored else ""
        raise DataColumnCastValidationError(
            f"{name}: column {series.name} has no value {', '.join(map(repr, absent))}, so this filter would select "
            f"nothing or leave every row in place.{hint}"
        )
    close = [match for value in absent for match in difflib.get_close_matches(str(value), levels, n=3, cutoff=0.6)]
    hint = f" Closest values: {', '.join(dict.fromkeys(close))}." if close else (
        f" Values: {', '.join(levels[:20])}." if len(levels) <= 20 else "")
    raise DataColumnCastValidationError(
        f"{name}: column {series.name} has no value {', '.join(map(repr, absent))}, so this filter would select nothing "
        f"or leave every row in place.{hint}"
    )


def numeric_target(series: pd.Series, value):
    """Read numeric conditions in base ten before the column or browser can round a boundary."""
    dtype = series.dtype
    integer = pd.api.types.is_integer_dtype(dtype)
    if not (integer or pd.api.types.is_float_dtype(dtype)) or value is None:
        return value
    if not isinstance(value, str):
        if not integer and type(value) is int and (not finite_number(value) or is_wide(value)):
            raise DataColumnCastValidationError(
                f"Column {series.name!r} cannot hold {value} exactly. Use an integer or text column."
            )
        return exact_target(series, value)
    number = decimal_literal(value)
    if number is None:
        raise DataColumnCastValidationError(
            f"The condition does not compare with the type of column {series.name!r}. Use an exact number."
        )
    if (integer and number.copy_abs() < 2**53 and re.fullmatch(r"[+-]?\d+", value)
            and isinstance(exact_target(series, value), str)):
        raise DataColumnCastValidationError(
            f"Column {series.name!r} needs an integer. Remove the quotes or use a text column."
        )
    if number == 0:
        return 0
    if -324 <= number.adjusted() <= 308:
        if number == number.to_integral_value():
            whole = int(number)
            if integer and -(2**63) <= whole < 2**64:
                return whole
            if not integer and float(number) == whole:
                return float(number)
        elif Decimal(str(float(number))) == number:
            return float(number)
    raise DataColumnCastValidationError(
        f"Column {series.name!r} needs an exact number. Rescale it or use text for identifiers."
    )


def condition_value(series, value, *, exact=True):
    read = numeric_target if exact else exact_target
    if isinstance(value, (list, tuple)):
        return [read(series, item) for item in value]
    return read(series, value)


def check_subset_filters(frame, spec):
    """Use execution's filter semantics on the bound columns only. Keep source values local."""
    filters = spec.get("filters")
    if not isinstance(filters, list) or not filters:
        return None
    for index, item in enumerate(filters):
        if not isinstance(item, dict) or not isinstance(column := item.get("column"), str) or column not in frame:
            return None
        name = f"subset.filters[{index}]"
        try:
            _subset_filter_mask(frame[column], item, name, suggest=False)
        except DataColumnCastValidationError as exc:
            cause = (f"{name}: its value does not compare with the type of column {column!r}"
                     if str(exc).startswith(f"{name} could not be applied") else str(exc))
            raise DataColumnCastValidationError(
                f"{cause.rstrip('.')}. Verify the operator, type and exact values using permitted summaries."
            ) from None
    return "Individual filters are valid. The combined sample is checked at execution."


def _subset_filter_mask(series: pd.Series, filter_spec: Mapping[str, Any], name: str, *, suggest=True, exact=True) -> pd.Series:
    filter_keys = _require_nested_keys(
        filter_spec,
        name=name,
        required={"column", "op"},
        optional={"value"},
    )
    column = _require_non_empty_string(filter_keys["column"], f"{name}.column")
    operator = _require_non_empty_string(filter_keys["op"], f"{name}.op")
    if operator not in SUBSET_FILTER_OPERATORS:
        raise DataColumnCastValidationError(
            f"{name}.op must be one of: {', '.join(sorted(SUBSET_FILTER_OPERATORS))}"
        )
    has_value = "value" in filter_keys
    if operator in {"is_missing", "not_missing"}:
        if has_value:
            raise DataColumnCastValidationError(
                f"{name}.value is not allowed for {operator}"
            )
    elif not has_value:
        raise DataColumnCastValidationError(f"{name}.value is required for {operator}")

    value = condition_value(series, filter_keys.get("value"), exact=exact)
    try:
        if operator in {"gt", "ge", "lt", "le"}:
            check_order(series, [value])
        if operator in {"eq", "ne", "in", "not_in"}:
            scalar = operator in {"eq", "ne"}
            if not scalar and (not isinstance(value, list) or not value):
                raise DataColumnCastValidationError(
                    f"{name}.value must be a non-empty list for {operator}"
                )
            targets = [value] if scalar else value
            exclude = operator in {"ne", "not_in"}
            matched = numeric_membership(series, targets, exclude=exclude)
            mask, absent = value_membership(series, targets, exclude=exclude) if matched is None else matched
            _refuse_absent_values(series, absent, name, suggest=suggest)
            return mask
        elif operator == "gt":
            mask = series.notna() & series.gt(value)
        elif operator == "ge":
            mask = series.notna() & series.ge(value)
        elif operator == "lt":
            mask = series.notna() & series.lt(value)
        elif operator == "le":
            mask = series.notna() & series.le(value)
        elif operator == "between":
            if not isinstance(value, list) or len(value) != 2:
                raise DataColumnCastValidationError(
                    f"{name}.value must contain exactly two bounds for between"
                )
            lower, upper = value
            try:
                check_order(series, [lower, upper])
            except ValueError as exc:
                if "bound" in str(exc):
                    raise DataColumnCastValidationError(f"{name}.value {exc}") from exc
                raise
            mask = series.notna() & series.ge(lower) & series.le(upper)
        elif operator == "is_missing":
            mask = series.isna()
        else:
            mask = series.notna()
    except DataColumnCastValidationError:
        raise
    except (TypeError, ValueError) as exc:
        raise DataColumnCastValidationError(
            f"{name} could not be applied to column {column!r}: {exc}"
        ) from exc
    if not isinstance(mask, pd.Series):
        raise DataColumnCastValidationError(f"{name} did not produce a row mask")
    return mask.fillna(False).astype(bool)


def with_exact_targets(frame: pd.DataFrame, parameters: Mapping[str, Any], *, current=True) -> dict[str, Any]:
    """Filter and recode parameters with the integers the operation compared, for a script that has only the parameters."""
    exact = dict(parameters)
    if isinstance(exact.get("filters"), list):
        exact["filters"] = [
            {**item, "value": condition_value(frame[item["column"]], item["value"], exact=current)}
            if "value" in item else item for item in exact["filters"]]
    if current and isinstance(exact.get("equals"), Mapping):
        exact["equals"] = {name: numeric_target(frame[name], v) for name, v in exact["equals"].items()}
    if current and isinstance(exact.get("strategies"), list):
        exact["strategies"] = [
            {**item, "value": numeric_target(frame[item["column"]], item["value"])}
            if "value" in item else item for item in exact["strategies"]]
    if isinstance(exact.get("rules"), list) and exact.get("column") in frame.columns:
        exact["rules"] = [{**rule, "from": exact_target(frame[exact["column"]], rule["from"]),
                           "to": recode_label(rule["to"])} for rule in exact["rules"]]
    return exact


def _recode_value(value: Any, name: str) -> Any:
    if value is None or isinstance(value, str) and value:
        return value
    if finite_number(value):
        return value
    raise DataColumnCastValidationError(f"{name} must be a finite number, a non-empty string or null")


def _recode_static_check(parameters: Mapping[str, Any]) -> tuple[str, str]:
    """The checks that need no data: shape of the parameters and rules."""

    _reject_unknown_parameters(parameters, {"column", "output", "rules"}, "recode")
    column = _require_non_empty_string(parameters.get("column"), "recode.column")
    output = _require_non_empty_string(parameters.get("output"), "recode.output")
    rules = parameters.get("rules")
    if not isinstance(rules, list) or not rules:
        raise DataColumnCastValidationError("recode.rules must be a non-empty list")
    for index, rule in enumerate(rules):
        parsed = _require_nested_keys(rule, name=f"recode.rules[{index}]", required={"from", "to"}, optional=set())
        if parsed["from"] == "else" and index != len(rules) - 1:
            raise DataColumnCastValidationError("recode: the else rule must come last")
        origin = parsed["from"]
        if isinstance(origin, Mapping):
            if set(origin) != {"low", "high"}:
                raise DataColumnCastValidationError(f"recode.rules[{index}].from range needs exactly low and high")
            low, high = origin["low"], origin["high"]
            if not valid_range(low, high):
                raise DataColumnCastValidationError(f"recode.rules[{index}].from range must be finite numbers with low <= high")
        elif origin not in ("else", "missing"):
            if _recode_value(origin, f"recode.rules[{index}].from") is None:
                raise DataColumnCastValidationError(f"recode.rules[{index}].from: use \"missing\" to match missing values")
        if parsed["to"] != "copy":
            try:
                target = recode_label(parsed["to"])
            except ValueError as exc:
                raise DataColumnCastValidationError(f"recode.rules[{index}].to for {column}: {exc}") from exc
            _recode_value(target, f"recode.rules[{index}].to")
    return column, output


def _numeric_recode(source: pd.Series, rules: list) -> np.ndarray | None:
    if source.empty or len(rules) > 255:
        return None
    targets = [rule["to"] for rule in rules]
    intervals = []
    missing = 0
    for ordinal, rule in enumerate(rules, 1):
        origin = rule["from"]
        if origin == "missing":
            missing = missing or ordinal
            intervals.append((1, 0))
        elif origin == "else":
            intervals.append(None)
        elif isinstance(origin, Mapping):
            intervals.append((origin["low"], origin["high"]))
        else:
            intervals.append((origin, origin))
    return numeric_interval_labels(source, intervals, targets, missing_code=missing, require_coverage=True)


def _prepare_recode(frame, parameters, right=None):
    column, output = _recode_static_check(parameters)
    _require_columns_exist(frame, [column], "recode")
    if output in frame.columns:
        raise DataColumnCastValidationError(
            f"recode.output {output!r} already exists; choose a new variable name"
        )
    return column, output


def _recode_into_new_column(frame: pd.DataFrame, parameters: Mapping[str, Any], *, version=2) -> pd.DataFrame:
    """SPSS RECODE ... INTO: map values and closed ranges of one column to codes.

    Rules apply in order and the first match wins; ranges include both ends;
    a missing source value stays missing unless a {"from": "missing"} rule
    maps it. Unlike SPSS, a non-missing value no rule covers is refused unless
    an {"from": "else"} rule says what it becomes, so a range with a gap
    cannot silently turn valid values into missing ones. A result that reads as
    numbers is numeric, unless a text in it is a code such as 007.
    """

    column, output = _prepare_recode(frame, parameters)
    rules = parameters["rules"]
    if type(version) is not int or version not in (1, 2):
        raise DataColumnCastValidationError(f"Unknown recode version {version!r}.")
    if any(isinstance(rule["to"], Mapping) for rule in rules):
        if version == 1:
            raise DataColumnCastValidationError("An explicit integer label needs recode version 2.")
        rules = [{**rule, "to": recode_label(rule["to"])} for rule in rules]
    source = keep_large_integers(frame[column]) if version == 1 else frame[column]
    numeric = pd.api.types.is_numeric_dtype(source) and not pd.api.types.is_bool_dtype(source)
    if numeric and (converted := _numeric_recode(source, rules)) is not None:
        out = frame.copy()
        out[output] = converted
        return out
    if version == 1:
        result = pd.Series(np.full(len(frame), None, dtype=object), index=frame.index, copy=False)
        copied = pd.Series(False, index=frame.index)
    else:
        numbers = np.zeros(len(source), dtype=np.intp)
    assigned = pd.Series(False, index=frame.index)
    missing = source.isna()
    strings = None
    origins = [rule["from"] for rule in rules]
    origins = [exact_target(source, value) for value in origins] if version == 1 else recode_origins(source, origins)
    for ordinal, (rule, origin) in enumerate(zip(rules, origins, strict=True), 1):
        target = rule["to"]
        if origin == "else":
            mask = ~assigned & ~missing
        elif origin == "missing":
            mask = ~assigned & missing
        elif isinstance(origin, Mapping):
            if not numeric:
                raise DataColumnCastValidationError(f"recode: ranges need a numeric column; {column} is not")
            low, high = origin["low"], origin["high"]
            mask = ~assigned & (source.between(low, high) if version == 1 else closed_interval(source, low, high))
        elif numeric:
            if isinstance(origin, str):
                raise DataColumnCastValidationError(f"recode: {origin!r} cannot match numeric column {column}")
            mask = ~assigned & ((source == origin) if version == 1 else closed_interval(source, origin, origin))
        else:
            if strings is None:
                strings = source.astype("string")
            mask = ~assigned & (strings == str(origin))
        if version == 1:
            result[mask] = source[mask] if target == "copy" else target
            if target == "copy":
                copied |= mask.fillna(False)
        else:
            numbers[mask.to_numpy(dtype=bool, na_value=False)] = ordinal
        assigned |= mask.fillna(False)
    unmatched = int((~assigned & ~missing).sum())
    if unmatched:
        examples = ", ".join(
            f"{value:.7g}" if isinstance(value, float) else str(value)
            for value in source[~assigned & ~missing].drop_duplicates().head(5)
        )
        raise DataColumnCastValidationError(
            f"recode: {unmatched} value(s) of {column} match no rule (e.g. {examples}); "
            'add rules for them or an {"from": "else"} rule saying what they become'
        )
    if version == 2:
        try:
            converted = recode_result(source, numbers, [rule["to"] for rule in rules], output)
        except ValueError as exc:
            raise DataColumnCastValidationError(str(exc)) from exc
        out = frame.copy()
        out[output] = converted
        return out
    wide = holds_wide_integer(source) or any(is_wide(rule["to"]) for rule in rules)
    converted = numbers_from_text(result)
    all_numeric = converted.notna().sum() == result.notna().sum() and not holds_codes(result)
    out = frame.copy()
    if not all_numeric:
        if numeric:
            result[copied] = source[copied].astype("string")
        out[output] = result.astype("string")
        return out
    if wide and any(is_wide(int(value)) for value in result.dropna() if isinstance(value, (int, np.integer))):
        converted = exact_integers(result)
        if converted is None:
            raise DataColumnCastValidationError(
                f"recode: {output} would mix decimals with integers of {column} that a decimal cannot hold. "
                "Give every value a whole number, or convert the codes to text first."
            )
    out[output] = converted
    return out


_WRAPPED = 2.0**62


def exact_integer_total(series: pd.Series) -> int:
    """The sum of an integer column of any size, added in two halves that cannot overflow."""
    present = series.dropna()
    wide = present.to_numpy(dtype=np.uint64 if pd.api.types.is_unsigned_integer_dtype(present) else np.int64)
    return (int((wide >> 32).sum()) << 32) + int((wide & 0xFFFFFFFF).sum())


def refuse_wrapped_sums(frame: pd.DataFrame, group_by: list[str], named: dict, result: pd.DataFrame) -> None:
    """Refuse a grouped integer sum that left its 64-bit type. A decimal sum shows the true size."""
    for output, item in named.items():
        series = frame[item.column]
        if item.aggfunc != "sum" or not pd.api.types.is_integer_dtype(series) or not series.notna().any():
            continue
        limits = np.iinfo(getattr(result[output].dtype, "numpy_dtype", result[output].dtype))
        if limits.min <= int(series.min()) * len(series) and int(series.max()) * len(series) <= limits.max:
            continue
        keys = [frame[key] for key in group_by]
        size = series.astype("float64").groupby(keys, dropna=False, sort=False).sum().to_numpy()
        wrapped = int((np.abs(size - result[output].to_numpy(dtype=np.float64, na_value=0)) > _WRAPPED).sum())
        if wrapped:
            raise DataColumnCastValidationError(
                f"aggregate: the sum of {item.column} is beyond the 64-bit integer range in {wrapped} group(s). "
                "Use the mean with the count, or rescale the column first."
            )


def keep_large_integers(series: pd.Series) -> pd.Series:
    """Make room for missing values without rounding integers that a decimal cannot hold."""
    if series.dtype not in (np.dtype("int64"), np.dtype("uint64")) or not holds_wide_integer(series):
        return series
    return series.astype("Int64" if series.dtype.kind == "i" else "UInt64")


def difference(series: pd.Series, periods: int) -> pd.Series:
    """Each value minus the one ``periods`` rows before. Integers keep their usual result type when it holds them."""
    if pd.api.types.is_bool_dtype(series):
        raise DataColumnCastValidationError(
            f"lag: column {series.name} holds true and false, which have no difference. Recode it to numbers first."
        )
    if not pd.api.types.is_integer_dtype(series):
        return series.diff(periods)
    native = getattr(series.dtype, "numpy_dtype", series.dtype)
    if native.kind == "i" and series.notna().any() and int(series.max()) - int(series.min()) <= min(np.iinfo(native).max, 2**53):
        return series.diff(periods)
    missing = series.isna().to_numpy(dtype=bool)
    values = series.to_numpy(dtype=native, na_value=0) if missing.any() else series.to_numpy(dtype=native)
    unknown = np.ones(len(values), dtype=bool)
    unknown[periods:] = missing[periods:] | missing[:-periods]
    whole, size = np.zeros(len(values), dtype=np.int64), np.zeros(len(values))
    bits, decimals = values.astype(np.int64), values.astype(np.float64)
    whole[periods:] = bits[periods:] - bits[:-periods]
    size[periods:] = decimals[periods:] - decimals[:-periods]
    whole[unknown] = 0
    wrapped = int(((np.abs(size - whole) > _WRAPPED) & ~unknown).sum())
    if wrapped:
        raise DataColumnCastValidationError(
            f"lag: the difference of {series.name} is beyond the 64-bit integer range in {wrapped} row(s). "
            "Rescale the column first."
        )
    exact = pd.Series(pd.arrays.IntegerArray(whole, unknown), index=series.index, name=series.name)
    usual = series.iloc[:0].diff(periods).dtype
    if isinstance(usual, np.dtype):
        fits = first_inexact_integer(pd.Series(whole), pd.Series(unknown)) is None
    else:
        limits = np.iinfo(usual.numpy_dtype)
        fits = not len(whole) or (limits.min <= whole.min() and whole.max() <= limits.max)
    return exact.astype(usual) if fits else exact
