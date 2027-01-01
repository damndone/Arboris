from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import datetime as dt
import re
from typing import Any, Literal

import numpy as np
import pandas as pd

from .column_types import DECIMAL_INTEGERS, LOSSY, applying, version_in_force
from .data_v2 import duplicate_count, holds_wide_integer, missing_count, needs_integer_contrasts, numbers_from_text

EPOCH = pd.Timestamp("1970-01-01")
MAX_EXACT_DIGITS = 15
SHOWN_VALUES = 5
MAX_TEXT_LEVELS = 20

MISSING_MARKERS = frozenset({
    "", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan", "1.#IND", "1.#QNAN",
    "<NA>", "N/A", "NA", "NULL", "NaN", "None", "n/a", "nan", "null",
})
CODE = rf"[+-]?(?:0\d.*|\d{{{MAX_EXACT_DIGITS + 1},}})"
_WHOLE_NUMBER = r"[+-]?\d+(?:\.\d*)?"
_CURRENCY = r"[$,€£¥\s%]"
_DATED = r".*(?:\d{4}|\d{1,2}\D\d{1,2}\D\d{2}).*"
Kind = Literal["number", "date", "text"]


def normalize_column_name(name: str) -> str:
    cleaned = re.sub(r"[^0-9a-zA-Z]+", "_", name.strip().lower())
    return re.sub(r"_+", "_", cleaned).strip("_")


def cleaned_column(artifacts, name: str) -> str:
    """Resolve a selected source header through this run's recorded, collision-free mapping."""
    if not name:
        return ""
    actions = artifacts.get("_actions") or ()
    if not actions or actions[0].get("action") != "normalize_column_names":
        return normalize_column_name(name)
    mapping = actions[0]["details"]
    if name in mapping:
        return mapping[name]
    normalized = normalize_column_name(name)
    if normalized and name == normalized and name in mapping.values():
        return name
    collisions = actions[1]["details"] if len(actions) > 1 and actions[1].get("action") == "deduplicate_column_names" else ()
    if not normalized or any(normalize_column_name(item["from"]) == normalized for item in collisions):
        raise ValueError(f"Choose an exact source column for {name!r} before fitting.")
    return normalized


def _unique_normalized_column_names(columns: pd.Index) -> tuple[list[str], list[dict[str, str]]]:
    counts: dict[str, int] = {}
    used: set[str] = set()
    normalized_columns: list[str] = []
    deduplicated: list[dict[str, str]] = []
    for column in columns:
        original = str(column)
        normalized = normalize_column_name(original)
        base = normalized or "column"
        counts[base] = counts.get(base, 0) + 1
        unique_name = base if counts[base] == 1 else f"{base}_{counts[base]}"
        while unique_name in used:
            counts[base] += 1
            unique_name = f"{base}_{counts[base]}"
        used.add(unique_name)
        normalized_columns.append(unique_name)
        if unique_name != normalized:
            deduplicated.append({"from": original, "to": unique_name})
    return normalized_columns, deduplicated


def cleaned_headers(columns: pd.Index) -> dict[str, str]:
    """Each source header with the name its column is given."""
    return dict(zip(map(str, columns), _unique_normalized_column_names(columns)[0], strict=True))


_NUMERIC_HEURISTIC_PATTERNS = (
    "year", "month", "age", "miles", "density", "score", "count",
    "claims", "days", "number", "num", "amount", "rate", "price",
    "cost", "value", "size", "weight", "volume", "sum",
)


@dataclass(frozen=True)
class ColumnReading:
    """``values`` typed as ``kind``. ``reason`` and ``examples`` explain text that was kept."""

    kind: Kind
    values: pd.Series
    reason: str | None = None
    examples: tuple[str, ...] = ()
    unread_rows: int = 0
    date_format: str | None = None


def chosen_as_text(series: pd.Series) -> bool:
    """Whether a person converted this column to text, which writes pandas' nullable text type."""
    return isinstance(series.dtype, pd.StringDtype) and series.dtype.na_value is pd.NA


def holds_codes(series: pd.Series) -> bool:
    """Whether a text value is a code, such as 007, that would change if it were read as a number."""
    return any(isinstance(value, str) and re.fullmatch(CODE, value.strip()) for value in series.dropna().unique())


def _text(series: pd.Series) -> pd.Series:
    """Every value as trimmed text, with a missing marker read as missing."""
    if not isinstance(series.dtype, pd.StringDtype):
        whole = series.map(lambda value: isinstance(value, float) and value.is_integer(), na_action="ignore")
        series = series.where(~whole.eq(True), series.map(lambda value: int(value) if isinstance(value, float)
                                                          and value.is_integer() else value, na_action="ignore"))
        series = series.astype(object).where(series.notna(), None).astype("str")
    trimmed = series.str.strip()
    return trimmed.mask(trimmed.isin(MISSING_MARKERS))


def _examples(values: pd.Series) -> tuple[str, ...]:
    return tuple(str(value) for value in values.drop_duplicates().head(SHOWN_VALUES))


def _kept(series: pd.Series, text: pd.Series, reason: str, unread: pd.Series) -> ColumnReading:
    values = series if isinstance(series.dtype, pd.StringDtype) else text
    return ColumnReading("text", values, reason, _examples(text[unread]), int(unread.sum()))


def _as_dates(text: pd.Series) -> tuple[pd.Series, str] | None:
    """Dates when every value is one. A month and day are read month first unless a value rules it out."""
    present = text.dropna()
    unique = pd.Series(present.unique(), dtype="str")
    if unique.empty:
        return None
    if unique.str.fullmatch(r"\d{8}").all():
        formats: tuple[str | None, ...] = ("%Y%m%d",)
    elif unique.str.fullmatch(_WHOLE_NUMBER).any() or not unique.str.fullmatch(_DATED).all():
        return None
    elif _school_years(unique):
        return None
    else:
        formats = (None, "dayfirst")
    for chosen in formats:
        try:
            parsed = (pd.to_datetime(unique, dayfirst=True) if chosen == "dayfirst"
                      else pd.to_datetime(unique, format=chosen))
        except (ValueError, TypeError, OverflowError):
            continue
        if not pd.api.types.is_datetime64_any_dtype(parsed) or parsed.isna().any():
            continue
        lookup = pd.Series(parsed.array, index=unique)
        return pd.Series(lookup.reindex(text).array, index=text.index), _date_order(unique, parsed)
    return None


def _date_order(unique: pd.Series, parsed: pd.Series) -> str:
    leading = unique.str.extract(r"^(\d{1,2})\D\d{1,2}\D", expand=False)
    if leading.isna().any():
        return "year first"
    return "month first" if (leading.astype("int64") == parsed.dt.month).all() else "day first"


def _school_years(unique: pd.Series) -> bool:
    """``2009-10`` with ``2010-11`` names school years, not October 2009 and November 2010."""
    parts = unique.str.extract(r"^(\d{4})\D(\d{2})$")
    if parts.isna().to_numpy().any() or len(unique) < 2:
        return False
    first, second = (parts[column].astype("int64") for column in (0, 1))
    return bool(((first + 1) % 100 == second).all())


def read_column(series: pd.Series, *, named_as_date: bool = False) -> ColumnReading:
    """The type an analysis gives this column. Values are never dropped."""
    dtype = series.dtype
    if pd.api.types.is_numeric_dtype(dtype):
        return ColumnReading("number", series)
    if pd.api.types.is_datetime64_any_dtype(dtype):
        return ColumnReading("date", series)
    if chosen_as_text(series):
        return ColumnReading("text", series, "chosen")
    if isinstance(dtype, pd.CategoricalDtype) or pd.api.types.is_timedelta64_dtype(dtype):
        return ColumnReading("text", series)
    if dtype == object:
        kinds = set(series.dropna().map(type))
        if kinds and kinds <= {bool, np.bool_}:
            return ColumnReading("number", pd.to_numeric(series))
        if kinds and all(issubclass(kind, (dt.date, np.datetime64)) for kind in kinds):
            return ColumnReading("date", pd.to_datetime(series))
    text = _text(series)
    present = text.notna()
    if not present.any():
        return ColumnReading("text", series)
    if named_as_date and (dates := _as_dates(text)) is not None:
        return ColumnReading("date", dates[0], date_format=dates[1])
    numbers = numbers_from_text(text)
    unread = present & numbers.isna()
    if unread.all() or (unread == present).all():
        return ColumnReading("text", series if isinstance(dtype, pd.StringDtype) else text)
    if unread.any():
        return _kept(series, text, "other_values", unread)
    codes = text.str.fullmatch(CODE).fillna(False).astype(bool)
    if codes.any():
        return _kept(series, text, "codes", codes)
    if version_in_force() >= DECIMAL_INTEGERS and numbers.dtype.kind == "f" and numbers.abs().max() >= 2**53:
        from .data_v2 import checked_numbers, decimal_integers

        whole = decimal_integers(text)
        if whole is not None:
            return ColumnReading("number", whole)
        unsafe = present & checked_numbers(text).isna()
        if unsafe.any():
            return _kept(series, text, "other_values", unsafe)
    return ColumnReading("number", numbers)


class OutcomeNotNumeric(ValueError):
    """An outcome that would lose rows if it were read as a number. The evidence names the values."""

    code = "OUTCOME_NOT_NUMERIC"

    def __init__(self, message: str, column: str, reading: ColumnReading) -> None:
        super().__init__(message)
        self.evidence = {"column": column, "values": list(reading.examples), "rows": reading.unread_rows}


def as_outcome(series: pd.Series) -> pd.Series:
    """The numeric outcome of a fit, or a refusal instead of a sample without the unreadable rows."""
    name = str(series.name)
    reading = read_column(series)
    if reading.kind == "number":
        return reading.values
    if reading.kind == "date":
        raise OutcomeNotNumeric(f"Outcome {name!r} is a date. Compute the days between two dates first, then model "
                                "that number.", name, reading)
    text = _text(reading.values)
    amounts = numbers_from_text(text.str.replace(_CURRENCY, "", regex=True))
    present = text.notna()
    if present.any() and not (present & amounts.isna()).any() and reading.reason not in ("codes", "chosen"):
        return amounts
    if reading.reason in ("codes", "chosen"):
        raise OutcomeNotNumeric(f"Outcome {name!r} is stored as text. Change its type to Number before fitting this "
                                "model.", name, reading)
    if reading.reason is None:
        raise ValueError(
            f"Column {name!r} is non-numeric and could not be converted. "
            "Check that the correct sheet, column, and transpose setting are selected.")
    raise OutcomeNotNumeric(f"Outcome {name!r} holds text in {reading.unread_rows} row(s) that is not a number. Recode "
                            "it to a number or to missing, then fit again.", name, reading)


def days_since_epoch(series: pd.Series) -> pd.Series:
    """Days since 1970-01-01, as R's lm reads a Date. Exact, because every value is a whole day."""
    dates = series.dt.tz_localize(None) if getattr(series.dtype, "tz", None) is not None else series
    return (dates - EPOCH) / pd.Timedelta(days=1)


class PredictorRefused(ValueError):
    """A predictor with no single numeric or categorical reading. The person chooses one."""

    def __init__(self, code: str, message: str, column: str) -> None:
        super().__init__(message)
        self.code = code
        self.evidence = {"column": column}


def as_predictor(series: pd.Series, *, categorical: bool = False) -> pd.Series:
    """The predictor a fit reads: a number, a date as days, or text whose values become categories.

    ``categorical`` says the person declared the column nominal or ordinal, which settles how text is read.
    """
    name = str(series.name)
    reading = read_column(series)
    if reading.kind == "date":
        days = days_since_epoch(reading.values)
        observed = days.dropna()
        if (observed != np.floor(observed)).any():
            raise PredictorRefused(
                "PREDICTOR_HAS_TIME_OF_DAY",
                f"Predictor {name!r} has a time of day, so its coefficient has no agreed unit. Compute the seconds, hours "
                "or days you want as a new column, then use that column.", name)
        return days.rename(series.name)
    if reading.kind == "text" and reading.reason != "chosen" and not categorical and reading.values.nunique() > MAX_TEXT_LEVELS:
        raise PredictorRefused(
            "PREDICTOR_TYPE_UNDECIDED",
            f"Predictor {name!r} holds text and has more than {MAX_TEXT_LEVELS} different values. Change its type to Text "
            "to use one category per value, or to Number or Date to use its size.", name)
    return reading.values


def as_time(series: pd.Series) -> pd.Series:
    """The time axis of a panel. Padded periods such as 01 to 12 are ordered numbers, not codes."""
    reading = read_column(series)
    return pd.to_numeric(reading.values) if reading.reason == "codes" else series


def numbers_to_fit(frame: pd.DataFrame, measured: Iterable[str]) -> pd.DataFrame:
    """Integer columns with blanks as the decimals a fit computes with.

    A long identifier that a decimal would merge with another keeps its integers unless the fit measures it,
    so clusters and panels stay apart.
    """
    measured = set(measured)
    decimals = {}
    for name in frame.columns if version_in_force() != LOSSY and frame.columns.is_unique else ():
        series = frame[name]
        if not isinstance(series.dtype, pd.api.extensions.ExtensionDtype) or not (
                pd.api.types.is_integer_dtype(series.dtype) and series.hasnans):
            continue
        if version_in_force() >= DECIMAL_INTEGERS and needs_integer_contrasts(series):
            continue
        plain = series.to_numpy(dtype=np.float64, na_value=np.nan)
        if name in measured or not holds_wide_integer(series) or len(np.unique(plain[~np.isnan(plain)])) == series.nunique():
            decimals[name] = pd.Series(plain, index=frame.index)
    return frame.assign(**decimals) if decimals else frame


def with_fitted_dates(frame: pd.DataFrame, predictors: Iterable[str], version: int) -> pd.DataFrame:
    """A saved run's cleaned dataset with its date predictors in days and its integers with blanks as decimals, as its fit read them."""
    predictors = list(predictors)
    if version == LOSSY:
        return frame
    dates = [name for name in dict.fromkeys(predictors)
             if name in frame.columns and pd.api.types.is_datetime64_any_dtype(frame[name])]
    frame = frame.assign(**{name: days_since_epoch(frame[name]) for name in dates}) if dates else frame
    with applying(version):
        return numbers_to_fit(frame, predictors)


def _type_columns(frame: pd.DataFrame, date_candidates: list[str], actions: list[dict[str, Any]]) -> None:
    """Give each column its type without losing a value, and record what changed or why text was kept."""
    dated = tuple(normalize_column_name(candidate) for candidate in date_candidates)
    for column in list(frame.columns):
        original = frame[column]
        reading = read_column(original, named_as_date=any(
            column == name or column.startswith(f"{name}_") for name in dated))
        if reading.values is not original:
            frame[column] = reading.values
        if reading.kind == "text":
            if reading.reason:
                actions.append({"action": "keep_text", "column": column, "reason": reading.reason,
                                "values": list(reading.examples), "rows": reading.unread_rows})
        elif reading.kind == "date":
            if not pd.api.types.is_datetime64_any_dtype(original.dtype):
                actions.append({"action": "parse_date_candidate", "column": column, "order": reading.date_format})
        elif not pd.api.types.is_numeric_dtype(original.dtype):
            markers = missing_count(reading.values) - missing_count(original)
            actions.append({"action": "coerce_to_numeric", "column": column, "original_dtype": str(original.dtype),
                            "conversion_rate": 1.0, "missing_markers": int(markers)})


def _coerce_numeric_like_columns(
    frame: pd.DataFrame,
    date_candidates: list[str],
    actions: list[dict[str, Any]],
) -> None:
    normalized_date_candidates = {normalize_column_name(c) for c in date_candidates}
    for col in list(frame.columns):
        if col in normalized_date_candidates:
            continue
        dtype = frame[col].dtype
        if pd.api.types.is_numeric_dtype(dtype):
            continue
        is_likely_numeric = any(pat in col.lower() for pat in _NUMERIC_HEURISTIC_PATTERNS)
        threshold = 0.80 if is_likely_numeric else 0.90
        numeric = pd.to_numeric(frame[col], errors="coerce")
        total = np.int64(len(numeric))
        good = total - missing_count(numeric)
        if total > 0 and (good / total) >= threshold:
            frame[col] = numeric
            actions.append({
                "action": "coerce_to_numeric",
                "column": col,
                "original_dtype": str(dtype),
                "conversion_rate": round(good / total, 4),
            })


def _parse_date_candidates(
    cleaned: pd.DataFrame, date_candidates: list[str], actions: list[dict[str, Any]],
) -> None:
    for candidate in date_candidates:
        normalized = normalize_column_name(candidate)
        for column in cleaned.columns:
            if column == normalized or column.startswith(f"{normalized}_"):
                if pd.api.types.is_numeric_dtype(cleaned[column]):
                    continue
                cleaned[column] = pd.to_datetime(cleaned[column], errors="coerce")
                actions.append({"action": "parse_date_candidate", "column": column})


def clean_frame(frame: pd.DataFrame, date_candidates: list[str]) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    actions: list[dict[str, Any]] = []
    cleaned = frame.copy()
    original_columns = list(cleaned.columns)
    normalized_columns, deduplicated = _unique_normalized_column_names(cleaned.columns)
    cleaned.columns = normalized_columns
    actions.append(
        {
            "action": "normalize_column_names",
            "details": {
                original: normalized
                for original, normalized in zip(original_columns, normalized_columns, strict=True)
            },
        }
    )
    if deduplicated:
        actions.append({"action": "deduplicate_column_names", "details": deduplicated})
    if version_in_force() == LOSSY:
        _parse_date_candidates(cleaned, date_candidates, actions)
        _coerce_numeric_like_columns(cleaned, date_candidates, actions)
    else:
        _type_columns(cleaned, date_candidates, actions)
    # Identical rows are kept: in survey and micro data they are distinct
    # observations (two respondents with the same answers), and dropping them
    # silently changed the sample. Removing true duplicates is an explicit
    # data.dedupe the user chooses, recorded in the analysis ledger.
    duplicates = duplicate_count(cleaned)
    if duplicates:
        actions.append({"action": "duplicate_rows_found", "rows": duplicates, "kept": True})
    return cleaned, actions
