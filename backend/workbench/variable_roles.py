"""Variable role inference for econometric workbench.

This module detects the likely econometric roles of variables (treatment,
categorical, proxy, exposure, id, time) by combining name-pattern matching
and data-type heuristics.  Each input variable receives a role entry for
every role category, with one of three statuses: "confirmed_by_rules",
"candidate", or "rejected".

Typical usage:

    roles = infer_variable_roles(df, x_vars=["x8_treatment", "city"], y_type="count")
    # roles -> {"x8_treatment": {"roles": [...]}, "city": {"roles": [...]}}
"""

from __future__ import annotations

from math import isfinite

import pandas as pd

from .data_v2 import numeric_traits

VARIABLE_ROLE_PATTERNS: dict[str, list[str]] = {
    "treatment": ["treatment", "treated", "intervention", "policy", "program", "assigned", "did", "post"],
    "proxy": ["proxy", "index", "score", "intensity", "interaction"],
    "categorical": ["region", "state", "city", "sector", "industry", "category", "type", "code", "group", "class", "level", "tier", "rank"],
    "exposure": ["exposure", "offset", "duration", "months", "time_at_risk", "population"],
    "id": ["id", "case_id", "user_id", "firm_id", "unit_id", "gvkey", "cusip", "permno"],
    "time": ["date", "time", "year", "month", "week", "quarter", "day"],
}


def _detect_name_hints(col_name: str) -> dict[str, list[str]]:
    """Match a column name against keyword patterns for each role category.

    The column name is lower-cased and checked for substring matches from
    VARIABLE_ROLE_PATTERNS.  Returns a dict mapping role names to the
    list of matched pattern strings.
    """
    name_lower = col_name.lower()
    hints: dict[str, list[str]] = {}
    for role, patterns in VARIABLE_ROLE_PATTERNS.items():
        matched = [p for p in patterns if p in name_lower]
        if matched:
            hints[role] = matched
    return hints


def _detect_data_hints(series: pd.Series, *, defer_nonfinite: bool = False) -> tuple[list[str], int]:
    """Derive data-type hints from a pandas Series.

    Possible hints returned:
        all_missing, binary_0_1, positive_numeric, integer,
        low_unique_numeric, numeric, continuous, non_numeric,
        string_dtype, no_missing, high_missing, highly_unique
    """
    hints: list[str] = []
    traits = numeric_traits(series)
    data = series.dropna() if traits is None else series
    observed = len(data) if traits is None else traits.observed
    if not observed:
        return ["all_missing"], 0
    if traits and not traits.binary and observed < len(series):
        data = series.dropna()
    nunique = 2 if traits and traits.binary else int(data.nunique())
    if nunique == 2 and (traits.binary if traits else set(data.unique()) <= {0, 1}):
        hints.append("binary_0_1")
    if pd.api.types.is_numeric_dtype(data):
        positive = traits.positive if traits else (data > 0).all()
        if positive:
            hints.append("positive_numeric")
        integral = traits.integral if traits else (
            data.dtype.kind in ("i", "u")
            or all((not defer_nonfinite or isfinite(s)) and s == int(s) for s in data if pd.notna(s))
        )
        if integral:
            hints.append("integer")
        if nunique <= 20 and nunique >= 3:
            hints.append("low_unique_numeric")
        hints.append("continuous" if nunique > 20 else "numeric")
    else:
        hints.append("non_numeric")
    # Only use pandas string dtype check (no isinstance fallback).
    if pd.api.types.is_string_dtype(data):
        hints.append("string_dtype")
    if observed / len(series) > 0.95:
        hints.append("no_missing")
    elif observed / len(series) < 0.5:
        hints.append("high_missing")
    if nunique / max(observed, 1) > 0.95:
        hints.append("highly_unique")
    return hints, nunique


def infer_variable_roles(
    frame: pd.DataFrame,
    x_vars: list[str],
    y_type: str | None = None,
    *,
    defer_nonfinite: bool = False,
) -> dict:
    """Infer econometric roles for each variable in *x_vars*.

    Missing columns in *frame* are silently skipped (no special key).

    Returns a flat dict keyed by variable name, e.g.:
        {"x8_treatment": {"roles": [...]}, "x7_region_code": {"roles": [...]}}

    Each ``"roles"`` value is a list of dicts with keys:
        role, status, confidence, evidence, needs_user_confirmation
        (and optionally context_required for exposure).
    """
    return {
        var: {"roles": _column_roles(frame[var], str(var), y_type, defer_nonfinite=defer_nonfinite)}
        for var in x_vars if var in frame.columns
    }


def _column_roles(series: pd.Series, name: str, y_type: str | None, *, defer_nonfinite: bool = False) -> list[dict]:
    name_hints = _detect_name_hints(name)
    data_hints, nunique = _detect_data_hints(series, defer_nonfinite=defer_nonfinite)
    is_datetime = pd.api.types.is_datetime64_any_dtype(series)
    binary = "binary_0_1" in data_hints
    low_cardinality = 3 <= nunique <= 20
    roles: list[dict] = []

    def record(role: str, status: str = "rejected", confidence: float = 0.0) -> None:
        hints = data_hints + ["datetime_dtype"] if role == "time" and is_datetime else data_hints
        entry = {
            "role": role,
            "status": status,
            "confidence": confidence,
            "evidence": {"name_hints": name_hints.get(role, []), "data_hints": hints, "unique_count": nunique},
            "needs_user_confirmation": status == "candidate",
        }
        if role == "exposure" and status == "candidate":
            entry["context_required"] = "count_model"
        roles.append(entry)

    if "treatment" in name_hints:
        if binary:
            record("treatment", "confirmed_by_rules", 0.9)
        else:
            record("treatment", "candidate", 0.6)
    elif binary:
        record("treatment", "candidate", 0.5)
    else:
        record("treatment")

    if "string_dtype" in data_hints:
        record("categorical", "confirmed_by_rules", 0.95)
    elif "categorical" in name_hints and low_cardinality:
        record("categorical", "confirmed_by_rules", 0.85)
    elif low_cardinality and not binary and not is_datetime:
        record("categorical", "candidate", 0.55)
    else:
        record("categorical")

    if "proxy" in name_hints:
        record("proxy", "candidate", 0.7 if "continuous" in data_hints else 0.5)
    else:
        record("proxy")

    if "exposure" in name_hints and "positive_numeric" in data_hints:
        record("exposure", "candidate", 0.85 if y_type == "count" else 0.55)
    else:
        record("exposure")

    if "id" not in name_hints:
        record("id")
    elif "highly_unique" in data_hints:
        record("id", "confirmed_by_rules", 0.85)
    else:
        record("id", "candidate", 0.6)

    if is_datetime:
        record("time", "confirmed_by_rules", 0.95)
    elif "time" in name_hints:
        record("time", "candidate", 0.7)
    else:
        record("time")
    return roles
