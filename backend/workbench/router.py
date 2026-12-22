from __future__ import annotations

from enum import Enum
from typing import Any

import pandas as pd

from .data_v2 import bounded_distinct_count, duplicate_count, numeric_group_sizes
from .domain import DatasetKind


def classify_dataset(
    frame: pd.DataFrame, id_candidates: list[str], time_candidates: list[str]
) -> dict[str, Any]:
    ids = [column for column in id_candidates if column in frame.columns]
    times = [column for column in time_candidates if column in frame.columns]
    labels: list[str] = []
    if not times:
        return {
            "kind": DatasetKind.CROSS_SECTION.value,
            "confidence": 0.75,
            "secondary_labels": labels,
            "evidence": ["no_time_candidate"],
        }
    time_col = times[0]
    if ids:
        id_col = ids[0]
        duplicate_pairs = duplicate_count(frame, [id_col, time_col], stop_at_first=True)
        if duplicate_pairs:
            return {
                "kind": DatasetKind.UNKNOWN_MIXED.value,
                "confidence": 0.4,
                "secondary_labels": ["id_time_not_unique"],
                "evidence": [f"{id_col}-{time_col} duplicates"],
            }
        sizes = numeric_group_sizes(frame[id_col], frame[time_col])
        if sizes is None:
            counts = frame.groupby(id_col)[time_col].nunique()
            entities = int(frame[id_col].nunique())
        else:
            entities, smallest, largest = sizes
        obs_per_entity = float(len(frame)) / max(entities, 1)
        if obs_per_entity < 1.5:
            return {
                "kind": DatasetKind.CROSS_SECTION.value,
                "confidence": 0.7,
                "secondary_labels": ["no_repeated_entities"],
                "evidence": [f"id={id_col} has {entities} unique values in {len(frame)} rows"],
            }
        balanced = (
            bounded_distinct_count(counts, limit=2) == 1
            if sizes is None else entities > 0 and smallest == largest
        )
        if balanced:
            labels.append("panel_balanced")
        else:
            labels.append("panel_unbalanced")
        return {
            "kind": DatasetKind.PANEL.value,
            "confidence": 0.85,
            "secondary_labels": labels,
            "evidence": [f"id={id_col}", f"time={time_col}"],
        }
    sizes = numeric_group_sizes(frame[time_col])
    if sizes is None:
        per_time = frame.groupby(time_col).size()
        repeated = len(per_time) > 1 and per_time.max() > 1
    else:
        levels, _, largest = sizes
        repeated = levels > 1 and largest > 1
    if repeated:
        return {
            "kind": DatasetKind.REPEATED_CROSS_SECTION.value,
            "confidence": 0.7,
            "secondary_labels": ["multiple_observations_per_period"],
            "evidence": [f"time={time_col}"],
        }
    return {
        "kind": DatasetKind.TIME_SERIES.value,
        "confidence": 0.8,
        "secondary_labels": ["single_observation_per_period"],
        "evidence": [f"time={time_col}"],
    }


class YKind(str, Enum):
    BINARY = "binary"
    COUNT = "count"
    CONTINUOUS = "continuous"
    ORDINAL = "ordinal"
    NOMINAL = "nominal"


_POISSON_MAX_UNIQUE = 20
_COUNT_NAME_PATTERNS = ("count", "event", "events", "num", "number", "frequency", "freq")


def _looks_like_count_name(name: str) -> bool:
    lowered = name.lower()
    return any(pattern in lowered for pattern in _COUNT_NAME_PATTERNS)


def detect_y_kind(frame: pd.DataFrame, y: str) -> YKind:
    series = frame[y].dropna()
    nunique = bounded_distinct_count(series, limit=_POISSON_MAX_UNIQUE + 1)
    if nunique == 2:
        unique_vals = set(series.unique())
        if unique_vals <= {0, 1} or unique_vals <= {True, False}:
            return YKind.BINARY
        return YKind.CONTINUOUS
    # Preserve the historical numeric routing above while making categorical
    # outcome semantics explicit.  Ordered pandas categoricals are the only
    # automatic source of ordinal semantics; unordered/string outcomes are
    # nominal.  A two-level categorical outcome remains on the legacy binary
    # boundary so existing default routing does not drift.
    if nunique > 2 and isinstance(series.dtype, pd.CategoricalDtype):
        return YKind.ORDINAL if series.dtype.ordered else YKind.NOMINAL
    if nunique > 2 and (
        pd.api.types.is_object_dtype(series.dtype)
        or pd.api.types.is_string_dtype(series.dtype)
    ):
        return YKind.NOMINAL
    if nunique >= 3 and pd.api.types.is_numeric_dtype(series):
        is_nonnegative_integer = (
            (series >= 0).all()
            and (series == series.astype(int)).all()
        )
        if is_nonnegative_integer and (
            nunique <= _POISSON_MAX_UNIQUE or _looks_like_count_name(y)
        ):
            return YKind.COUNT
    return YKind.CONTINUOUS
