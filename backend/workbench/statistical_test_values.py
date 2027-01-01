"""Shared statistical-test constants, the contract error and finite-float conversion."""

from __future__ import annotations

import json
import math
from itertools import combinations
from typing import Any
import numpy as np
import pandas as pd


CATEGORY_MAX_UNIQUE = 20


class StatisticalTestContractError(ValueError):
    """A requested statistical comparison lacks explicit semantic columns."""


def require_real_values(values, label, error=TypeError):
    if pd.api.types.is_complex_dtype(getattr(values, "dtype", None)):
        raise error(f"{label} contains complex values. Choose a real-valued measurement before analysis.")


def measurement_unit(peak):
    """Use a binary unit when fourth powers of measurements or their spacing can leave the normal range."""
    exponent = math.frexp(peak)[1]
    limits = np.finfo(float)
    if 4*(exponent - limits.nmant - 1) > limits.minexp and 4*(exponent + 1) < limits.maxexp:
        return 1.
    return math.ldexp(1., exponent - 1)


def normalized_groups(arrays):
    peak = max(max(abs(float(v.min())), abs(float(v.max()))) for v in arrays.values())
    unit = measurement_unit(peak)
    if unit == 1:
        return arrays, unit
    result = {key: v / unit for key, v in arrays.items()}
    for key, values in result.items():
        if not np.array_equal(values * unit, arrays[key]):
            raise StatisticalTestContractError(f"Group {key} spans incompatible scales. Rescale the outcome.")
    return result, unit


def group_labels(values):
    """Keep the text readable and distinguish typed levels before creating any string-keyed mapping."""
    labels = list(map(str, values))
    if len(set(labels)) == len(labels):
        return labels
    quoted = [json.dumps(value, ensure_ascii=False) if isinstance(value, str) else str(value) for value in values]
    if len(set(quoted)) != len(quoted):
        raise StatisticalTestContractError("Ambiguous group labels. Use a distinct text code for each group.")
    return quoted


def incomplete_groups(label, missing):
    return (f"Cannot compare all groups for {label}. Check {', '.join(map(str, missing))}. "
            "Use at least two observations per group and resolve non-finite outcomes, or report descriptive means.")


def graph_pairs(operation: str, focus: Any, columns: list[str]) -> list[tuple[str, str]]:
    if focus is None:
        return list(combinations(columns, 2))
    if not isinstance(focus, list) or len(focus) != 2 or focus[0] == focus[1] or any(
            column not in columns for column in focus):
        raise StatisticalTestContractError(
            f"{operation} focus names two different analysis columns; got {focus!r}")
    return [(str(focus[0]), str(focus[1]))]


def most_supported(shares: dict[str, float], estimate: str) -> str:
    return max(shares, key=lambda outcome: (shares[outcome], outcome == estimate))


def _safe_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(parsed):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


finite_or_none = _safe_float


def adjust_test_family(rows, *, across_groups=False):
    """Keep supported underflows in the native adjustment and recover their values on the log scale."""
    from .contracts.model.presentation import tail_fields
    from .econometrics.normalize import store_log_tail
    from .stats_v2 import adjust_probabilities

    eligible, probabilities, bounded = [], [], {}
    bh = "p_value_bh_across_groups" if across_groups else "p_value_corrected"
    holm = "p_value_holm_across_groups"
    for row in rows:
        raw = row.get("p_value")
        p = _safe_float(raw) if not across_groups or isinstance(raw, (int, float)) else None
        if "log_p_value" in row and tail_fields(row):
            bounded[len(eligible)] = row["log_p_value"]
            p = p or 0.
        if p is not None:
            eligible.append(row)
            probabilities.append(p)
        elif across_groups:
            row[holm] = row[bh] = None
    count = len(eligible)
    if not count:
        return 0
    if across_groups:
        adjusted_holm, adjusted_bh = adjust_probabilities(probabilities, "holm_bh")
    else:
        adjusted_bh = adjust_probabilities(probabilities, "fdr_bh")
    for index, row in enumerate(eligible):
        if across_groups:
            row[holm] = float(adjusted_holm[index])
        row[bh] = float(adjusted_bh[index])
        if not across_groups:
            row["correction_method"] = "fdr_bh"
    if bounded:
        with np.errstate(divide="ignore"):
            logs = np.log(probabilities)
        logs[list(bounded)] = list(bounded.values())
        order = np.argsort(logs)
        ranks = np.arange(1, count+1)
        ordered = logs[order]
        adjusted = ordered - np.log(ranks/count)
        adjusted[order] = np.minimum.accumulate(adjusted[::-1])[::-1]
        if across_groups:
            step_down = np.empty_like(ordered)
            step_down[order] = np.maximum.accumulate(ordered + np.log(ranks[::-1]))
        for index in bounded:
            store_log_tail(eligible[index], min(float(adjusted[index]), 0.), bh)
            if across_groups:
                store_log_tail(eligible[index], min(float(step_down[index]), 0.), holm)
    return count
