"""Immutable source audit and analysis-view preparation."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
import math
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

from workbench.native_io import canonical_frame_sha256
from workbench.data_v2 import checked_numbers, finite_series
from workbench.contracts.model.result_versions import fit_policy
from workbench.contracts.model.arma_garch import ArmaGarchAnalysisContract
from workbench.engine.packs.arma_garch.errors import (
    ArmaGarchDiagnostic,
    ArmaGarchInputError,
    diagnostic,
)


ROW_ID_COLUMN = "__wb_source_row_id__"
PARSED_TIME_COLUMN = "__wb_time__"
PARSED_VALUE_COLUMN = "__wb_value__"


@dataclass(frozen=True)
class TimeIndexAudit:
    original_row_count: int
    parsed_time_count: int
    invalid_time_count: int
    missing_time_count: int
    duplicate_timestamp_count: int
    already_sorted: bool
    minimum_time: object | None
    maximum_time: object | None
    adjacent_delta_distribution: Mapping[str, int]
    stable_frequency: bool
    inferred_frequency: str | None
    internal_gap_count: int
    timezone: str | None
    time_index_semantics: str
    lag_unit: str
    next_timestamp: str | None


@dataclass(frozen=True)
class DataQualityAudit:
    numeric_parse_failure_count: int
    missing_value_count: int
    nonfinite_value_count: int
    zero_value_count: int
    negative_value_count: int
    finite_value_count: int
    constant_series: bool
    near_constant_series: bool
    extreme_scale: bool
    estimated_candidate_count: int
    candidate_count_exceeds_sample: bool


@dataclass(frozen=True)
class AuditedAnalysisInput:
    _analysis_view: pd.DataFrame = field(repr=False)
    time_index: TimeIndexAudit
    data_quality: DataQualityAudit
    diagnostics: tuple[ArmaGarchDiagnostic, ...]
    source_hash_before: str
    source_hash_after: str
    source_unchanged: bool

    @property
    def analysis_view(self) -> pd.DataFrame:
        return self._analysis_view.copy(deep=True)


@dataclass(frozen=True)
class PreparedArmaGarchInput:
    contract: ArmaGarchAnalysisContract
    audited: AuditedAnalysisInput
    _analysis_view: pd.DataFrame = field(repr=False)
    _transformed_view: pd.DataFrame = field(repr=False)
    transform_profiles: Mapping[str, object]

    @property
    def analysis_view(self) -> pd.DataFrame:
        return self._analysis_view.copy(deep=True)

    @property
    def transformed_view(self) -> pd.DataFrame:
        return self._transformed_view.copy(deep=True)

    @property
    def selected_transform_profile(self) -> object:
        return self.transform_profiles[self.contract.transform]


def _checked_values(raw, column):
    if raw.dtype.kind not in "iuf":
        raw = raw.mask(raw.eq("").fillna(False))
    parsed = checked_numbers(raw)
    failed = (raw.notna() & parsed.isna()).to_numpy(dtype=bool)
    infinite = np.isinf(parsed.to_numpy(dtype=float, na_value=np.nan))
    bad = failed | infinite
    issue = None
    if bad.any():
        rows = (np.flatnonzero(bad)[:8] + 1).tolist()
        issue = diagnostic(
            "VALUE_PARSE_FAILED" if failed.any() else "NONFINITE_VALUES",
            f"Column {column!r} has {int(bad.sum())} invalid or nonfinite values at source rows "
            f"{', '.join(map(str, rows))}. Correct these values or explicitly declare missing codes before fitting.",
            evidence={"column": column, "source_rows": rows, "source_row_count": len(raw),
                      "numeric_parse_failure_count": int(failed.sum()), "missing_value_count": int(raw.isna().sum()),
                      "nonfinite_value_count": int(infinite.sum())},
            impact="Skipping an invalid observation would change the returns and the volatility estimate.",
        )
    return raw, parsed, issue


def audit_time_value_input(
    source: pd.DataFrame, contract: ArmaGarchAnalysisContract, *, declared_count: int = 0
) -> AuditedAnalysisInput:
    """Audit a source frame and return a sorted copy with stable row lineage."""

    if not isinstance(source, pd.DataFrame):
        raise TypeError("source must be a pandas DataFrame")
    missing_columns = [
        column
        for column in (contract.time_column, contract.value_column)
        if column not in source.columns
    ]
    if missing_columns:
        raise ArmaGarchInputError(
            diagnostic(
                "TIME_PARSE_FAILED" if contract.time_column in missing_columns else "VALUE_PARSE_FAILED",
                f"required column {missing_columns[0]!r} is absent",
                evidence={"column": missing_columns[0]},
                impact="The requested time/value mapping cannot be audited.",
            )
        )
    collisions = {
        ROW_ID_COLUMN,
        PARSED_TIME_COLUMN,
        PARSED_VALUE_COLUMN,
    }.intersection(str(column) for column in source.columns)
    if collisions:
        raise ArmaGarchInputError(
            diagnostic(
                "VALUE_PARSE_FAILED",
                "source columns collide with reserved analysis-view columns",
                evidence={"columns": sorted(collisions)},
                impact="Stable internal lineage columns cannot be created safely.",
            )
        )

    source_hash_before = dataframe_canonical_hash(source)
    raw_time = source[contract.time_column]
    raw_value = source[contract.value_column]
    parsed_time, time_kind, timezone = _parse_time(
        raw_time, contract.time_index_semantics
    )
    strict = fit_policy() >= 6
    issue = None
    if strict:
        raw_value, parsed_value, issue = _checked_values(raw_value, contract.value_column)
        invalid_time = raw_time.notna() & parsed_time.isna()
        if issue is None and invalid_time.any():
            rows = (np.flatnonzero(invalid_time)[:8] + 1).tolist()
            issue = diagnostic(
                "TIME_PARSE_FAILED",
                f"Correct column {contract.time_column!r} at source rows {', '.join(map(str, rows))} before fitting.",
                evidence={"source_rows": rows, "invalid_time_count": int(invalid_time.sum()),
                          "missing_time_count": int(raw_time.isna().sum())},
                impact="An invalid time cannot locate an observation or a gap.",
            )
    else:
        parsed_value = pd.to_numeric(raw_value, errors="coerce")
    # Stable source-row identity is assigned before any exclusion so the
    # analysis view still traces back to the original rows.
    row_ids = pd.Series(
        [f"source-row:{position:010d}" for position in range(len(source))],
        index=source.index,
    )

    # Confirmed exclusion of missing observations (the Do-file's `drop if
    # missing`). This removes non-observations only; it never fills,
    # interpolates, back-fills a calendar, or aggregates.
    excluded_missing_count = 0
    exclusions = {}
    if contract.missing_value_policy == "drop_missing_confirmed":
        keep = raw_value.notna() if strict else parsed_value.notna()
        excluded_missing_count = int((~keep).sum())
        if excluded_missing_count:
            if strict:
                ordered = keep.iloc[parsed_time.reset_index(drop=True).sort_values(kind="stable").index].to_numpy()
                gaps = np.diff(np.flatnonzero(ordered)) > 1
                exclusions = {"source_row_count": len(source), "analysis_row_count": len(source) - excluded_missing_count,
                              "excluded_blank_count": excluded_missing_count - declared_count,
                              "excluded_declared_count": declared_count, "bridged_gaps": int(gaps.sum())}
            raw_time = raw_time[keep]
            raw_value = raw_value[keep]
            parsed_time = parsed_time[keep]
            parsed_value = parsed_value[keep]
            row_ids = row_ids[keep]

    view = pd.DataFrame(index=parsed_value.index)
    view[contract.time_column] = parsed_time
    view[contract.value_column] = parsed_value.astype(float)
    view[ROW_ID_COLUMN] = row_ids
    view[PARSED_TIME_COLUMN] = parsed_time
    view[PARSED_VALUE_COLUMN] = parsed_value.astype(float)

    time_audit = _build_time_audit(
        raw_time, parsed_time, time_kind, timezone, contract
    )
    quality_audit = _build_quality_audit(raw_value, parsed_value, contract)
    diagnostics = _build_diagnostics(time_audit, quality_audit, len(raw_value))
    if issue is not None:
        diagnostics = (issue, *(d for d in diagnostics if d.code != issue.code))
    if exclusions:
        time_audit = replace(time_audit, original_row_count=len(source))
    if excluded_missing_count:
        diagnostics = (
            *diagnostics,
            diagnostic(
                "MISSING_OBSERVATIONS_EXCLUDED",
                "missing observations were excluded as confirmed by the analysis contract",
                evidence={
                    "excluded_missing_count": excluded_missing_count,
                    **exclusions,
                    "policy": contract.missing_value_policy,
                },
                impact=(
                    "Excluded rows are not observations; no value was filled, "
                    "interpolated, or aggregated."
                ),
                severity="information",
            ),
        )
    view = view.sort_values(
        [PARSED_TIME_COLUMN, ROW_ID_COLUMN], kind="mergesort", na_position="last"
    ).reset_index(drop=True)
    source_hash_after = dataframe_canonical_hash(source)
    return AuditedAnalysisInput(
        _analysis_view=view,
        time_index=time_audit,
        data_quality=quality_audit,
        diagnostics=diagnostics,
        source_hash_before=source_hash_before,
        source_hash_after=source_hash_after,
        source_unchanged=source_hash_before == source_hash_after,
    )


def prepare_arma_garch_input(
    source: pd.DataFrame, contract: ArmaGarchAnalysisContract, *, declared_count: int = 0
) -> PreparedArmaGarchInput:
    """Apply all blocking gates, then materialize only the confirmed transform."""

    audited = audit_time_value_input(source, contract, declared_count=declared_count)
    blocking = next(
        (item for item in audited.diagnostics if item.severity == "blocking"), None
    )
    if blocking is not None:
        raise ArmaGarchInputError(blocking)

    from workbench.engine.packs.arma_garch.transforms import (
        apply_transform,
        build_transform_profiles,
    )

    analysis_view = audited.analysis_view
    profiles = build_transform_profiles(analysis_view)
    selected = profiles[contract.transform]
    if not selected.eligible:
        details = {}
        message = f"confirmed transform {contract.transform!r} is not eligible"
        if fit_policy() >= 6 and selected.ineligibility_code == "LOG_REQUIRES_POSITIVE_VALUES":
            bad = analysis_view[PARSED_VALUE_COLUMN] <= 0
            rows = [int(row.split(":")[-1]) + 1 for row in analysis_view.loc[bad, ROW_ID_COLUMN].head(8)]
            details = {"column": contract.value_column, "source_rows": rows}
            message = (f"Column {contract.value_column!r} is not positive at source rows {', '.join(map(str, rows))}. "
                       "Correct those values or choose a transform without logs.")
        raise ArmaGarchInputError(
            diagnostic(
                selected.ineligibility_code or "INSUFFICIENT_OBSERVATIONS",
                message,
                evidence={
                    **details,
                    "transform": contract.transform,
                    "zero_value_count": audited.data_quality.zero_value_count,
                    "negative_value_count": audited.data_quality.negative_value_count,
                },
                impact="The confirmed transform cannot be computed without changing source values.",
                recommended_actions=(
                    {
                        "operation": "model.rerun",
                        "patch": {"transform": "level", "transform_confirmed": True},
                    },
                ),
            )
        )
    transformed_view = apply_transform(analysis_view, contract.transform)
    return PreparedArmaGarchInput(
        contract=contract,
        audited=audited,
        _analysis_view=analysis_view,
        _transformed_view=transformed_view,
        transform_profiles=MappingProxyType(dict(profiles)),
    )


def dataframe_canonical_hash(frame: pd.DataFrame) -> str:
    return canonical_frame_sha256(frame, _canonical_scalar)


def _canonical_scalar(value: object) -> object:
    if value is None:
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return {"type": "datetime", "value": pd.Timestamp(value).isoformat()}
    if type(value) is float:
        if math.isnan(value):
            return {"type": "missing"}
        if math.isinf(value):
            return {"type": "nonfinite", "value": "positive" if value > 0 else "negative"}
        return value
    if value is pd.NA or value is pd.NaT:
        return {"type": "missing"}
    if type(value) in {str, bool, int}:
        return value
    try:
        if bool(pd.isna(value)):
            return {"type": "missing"}
    except (TypeError, ValueError):
        pass
    return {"type": type(value).__name__, "value": str(value)}


def _parse_time(
    raw: pd.Series, semantics: str
) -> tuple[pd.Series, str, str | None]:
    if semantics == "observation_order":
        numeric = pd.to_numeric(raw, errors="coerce")
        if int(numeric.notna().sum()) == int(raw.notna().sum()):
            return numeric.astype(float), "numeric", None
    if pd.api.types.is_numeric_dtype(raw):
        return (
            pd.Series(pd.NaT, index=raw.index, dtype="datetime64[ns, UTC]"),
            "datetime",
            None,
        )
    parsed = pd.to_datetime(raw, errors="coerce", format="mixed", utc=True)
    return parsed, "datetime", _detect_timezone(raw)


def _detect_timezone(raw: pd.Series) -> str | None:
    dtype_tz = getattr(raw.dtype, "tz", None)
    if dtype_tz is not None:
        return str(dtype_tz)
    if isinstance(raw.dtype, np.dtype) and raw.dtype.kind == "M":
        return None
    zones: set[str] = set()
    saw_naive = False
    for value in raw.dropna():
        tzinfo = getattr(value, "tzinfo", None)
        if tzinfo is None and isinstance(value, str):
            try:
                tzinfo = pd.Timestamp(value).tzinfo
            except (TypeError, ValueError):
                continue
        if tzinfo is not None:
            zones.add(str(tzinfo))
        else:
            saw_naive = True
    if not zones:
        return None
    if len(zones) == 1 and not saw_naive:
        return next(iter(zones))
    labels = sorted([*zones, *(["naive"] if saw_naive else [])])
    return "mixed[" + ",".join(labels) + "]"


def _build_time_audit(
    raw: pd.Series,
    parsed: pd.Series,
    time_kind: str,
    timezone: str | None,
    contract: ArmaGarchAnalysisContract,
) -> TimeIndexAudit:
    missing = raw.isna()
    missing_count = int(missing.sum())
    invalid_count = int((~missing & parsed.isna()).sum())
    valid = parsed.dropna()
    duplicate_count = int(valid.duplicated(keep=False).sum())
    monotonic = valid.is_monotonic_increasing
    already_sorted = bool(monotonic and len(valid) == len(parsed))
    ordered = valid if monotonic else valid.sort_values(kind="mergesort")
    deltas = ordered.diff().iloc[1:]
    inferred_frequency = _infer_frequency(ordered, time_kind, deltas)
    internal_gaps = 0
    if time_kind == "datetime":
        counts = deltas.value_counts(sort=False)
        levels = counts.index
        if contract.time_index_semantics == "regular_calendar":
            internal_gaps = _regular_calendar_gap_count(counts)
    else:
        bits = deltas.dropna().to_numpy(dtype=float).view(np.uint64)
        counts = pd.Series(bits, copy=False).value_counts(sort=False)
        levels = counts.index.to_numpy(dtype=np.uint64).view(np.float64)
    delta_distribution = Counter()
    for delta, count in zip(levels, counts):
        delta_distribution[_render_delta(delta, time_kind)] += int(count)
    lag_unit = {
        "regular_calendar": "calendar interval",
        "business_or_trading_observations": "trading observation",
        "observation_order": "observation",
    }[contract.time_index_semantics]
    next_timestamp = _next_timestamp(
        ordered,
        inferred_frequency,
        time_kind,
        contract.time_index_semantics,
        internal_gaps,
    )
    return TimeIndexAudit(
        original_row_count=len(raw),
        parsed_time_count=len(valid),
        invalid_time_count=invalid_count,
        missing_time_count=missing_count,
        duplicate_timestamp_count=duplicate_count,
        already_sorted=already_sorted,
        minimum_time=_audit_time_value(ordered.iloc[0], time_kind) if len(ordered) else None,
        maximum_time=_audit_time_value(ordered.iloc[-1], time_kind) if len(ordered) else None,
        adjacent_delta_distribution=MappingProxyType(dict(sorted(delta_distribution.items()))),
        stable_frequency=inferred_frequency is not None and internal_gaps == 0,
        inferred_frequency=inferred_frequency if internal_gaps == 0 else None,
        internal_gap_count=internal_gaps,
        timezone=timezone,
        time_index_semantics=contract.time_index_semantics,
        lag_unit=lag_unit,
        next_timestamp=next_timestamp,
    )


def _build_quality_audit(
    raw: pd.Series, parsed: pd.Series, contract: ArmaGarchAnalysisContract
) -> DataQualityAudit:
    missing = raw.isna()
    parse_failures = int((~missing & parsed.isna()).sum())
    missing_values = int(missing.sum())
    numeric = parsed.to_numpy(dtype=float, na_value=np.nan)
    profile = finite_series(numeric)
    finite = np.ascontiguousarray(numeric) if profile.count == len(numeric) else numeric[np.isfinite(numeric)]
    spread = float(np.ptp(finite)) if profile.count else None
    constant = spread == 0.0
    scale = max(1.0, abs(float(np.mean(finite)))) if profile.count else 1.0
    near_constant = profile.count > 1 and not constant and spread <= scale * 1e-8
    extreme_scale = profile.max_abs > 1e12 or profile.min_nonzero_abs < 1e-12
    if contract.selection_mode == "manual":
        candidate_count = 1
    else:
        auto_mean_candidates = sum(
            1
            for p in range(contract.arma.auto_max_p + 1)
            for q in range(contract.arma.auto_max_q + 1)
            if p + q <= contract.arma.auto_max_total_order
        )
        constant_choices = 2 if contract.arma.constant_mode == "auto" else 1
        variance_candidates = (
            contract.variance.auto_arch_max_p
            + int(contract.variance.include_garch_1_1)
            + 1
        )
        candidate_count = auto_mean_candidates * constant_choices + variance_candidates
    return DataQualityAudit(
        numeric_parse_failure_count=parse_failures,
        missing_value_count=missing_values,
        nonfinite_value_count=profile.infinite,
        zero_value_count=profile.zeros,
        negative_value_count=profile.negatives,
        finite_value_count=profile.count,
        constant_series=constant,
        near_constant_series=near_constant,
        extreme_scale=extreme_scale,
        estimated_candidate_count=candidate_count,
        candidate_count_exceeds_sample=candidate_count > max(1, len(finite)),
    )


def _build_diagnostics(
    time: TimeIndexAudit, quality: DataQualityAudit, observations: int
) -> tuple[ArmaGarchDiagnostic, ...]:
    items: list[ArmaGarchDiagnostic] = []
    if time.timezone is not None and time.timezone.startswith("mixed["):
        items.append(
            diagnostic(
                "MIXED_TIMEZONE_INPUT",
                "time column contains mixed timezone or offset semantics",
                evidence={"timezone": time.timezone},
                impact="UTC ordering is retained, but calendar interpretation requires caution.",
                severity="warning",
            )
        )
    if time.invalid_time_count or time.missing_time_count:
        items.append(
            diagnostic(
                "TIME_PARSE_FAILED",
                "time values contain missing or unparseable entries",
                evidence={
                    "invalid_time_count": time.invalid_time_count,
                    "missing_time_count": time.missing_time_count,
                },
                impact="A complete ordered analysis view cannot be created.",
            )
        )
    if quality.numeric_parse_failure_count:
        items.append(
            diagnostic(
                "VALUE_PARSE_FAILED",
                "value column contains entries that are not numeric",
                evidence={"numeric_parse_failure_count": quality.numeric_parse_failure_count},
                impact="The confirmed numeric series cannot be constructed.",
            )
        )
    if quality.missing_value_count:
        items.append(
            diagnostic(
                "VALUE_PARSE_FAILED",
                "value column contains missing entries",
                evidence={"missing_value_count": quality.missing_value_count},
                impact="v1.8 does not fill or interpolate source values.",
                recommended_actions=(
                    {
                        "operation": "model.rerun",
                        "patch": {"missing_value_policy": "drop_missing_confirmed"},
                        "reason": (
                            f"Exclude the {quality.missing_value_count} blank rows of {observations} as "
                            "non-observations (no filling or interpolation)."
                        ),
                    },
                ),
            )
        )
    if time.duplicate_timestamp_count:
        items.append(
            diagnostic(
                "DUPLICATE_TIMESTAMP",
                "duplicate timestamps require an upstream data decision",
                evidence={"duplicate_timestamp_count": time.duplicate_timestamp_count},
                impact="v1.8 will not silently aggregate duplicate observations.",
            )
        )
    if quality.nonfinite_value_count:
        items.append(
            diagnostic(
                "NONFINITE_VALUES",
                "value column contains positive or negative infinity",
                evidence={"nonfinite_value_count": quality.nonfinite_value_count},
                impact="Non-finite values cannot enter transforms or estimation.",
            )
        )
    if quality.constant_series:
        items.append(
            diagnostic(
                "CONSTANT_SERIES",
                "all finite values are identical",
                evidence={"finite_value_count": quality.finite_value_count},
                impact="ARMA and conditional variance estimation are not identified.",
            )
        )
    if quality.finite_value_count < 3:
        items.append(
            diagnostic(
                "INSUFFICIENT_OBSERVATIONS",
                "at least three finite observations are required for transformation audit",
                evidence={"finite_value_count": quality.finite_value_count},
                impact="No supported transformed analysis view can be created.",
            )
        )
    if time.internal_gap_count:
        items.append(
            diagnostic(
                "INTERNAL_GAPS_UNCONFIRMED",
                "regular calendar index contains internal gaps",
                evidence={"internal_gap_count": time.internal_gap_count},
                impact="The Pack will not silently compress or fill a calendar index.",
            )
        )
    elif time.time_index_semantics == "regular_calendar" and not time.stable_frequency:
        items.append(
            diagnostic(
                "IRREGULAR_INDEX_UNCONFIRMED",
                "a stable regular-calendar frequency could not be inferred",
                evidence={"inferred_frequency": time.inferred_frequency},
                impact="A calendar lag and next timestamp cannot be stated safely.",
            )
        )
    if quality.near_constant_series:
        items.append(
            diagnostic(
                "NEAR_CONSTANT_SERIES",
                "series variation is extremely small relative to its level",
                evidence={"finite_value_count": quality.finite_value_count},
                impact="Optimization and diagnostics may be numerically fragile.",
                severity="warning",
            )
        )
    if quality.extreme_scale:
        items.append(
            diagnostic(
                "EXTREME_SCALE",
                "series has an extreme numeric scale",
                evidence={"finite_value_count": quality.finite_value_count},
                impact="Estimation may require an explicitly confirmed rescaling upstream.",
                severity="warning",
            )
        )
    if quality.candidate_count_exceeds_sample:
        items.append(
            diagnostic(
                "CANDIDATE_LIMIT_EXCEEDED",
                "the configured automatic candidate space is large relative to the sample",
                evidence={
                    "finite_value_count": quality.finite_value_count,
                    "estimated_candidate_count": quality.estimated_candidate_count,
                },
                impact="A later selection stage may shrink the candidate set or become inconclusive.",
                severity="warning",
            )
        )
    return tuple(items)


def _infer_frequency(ordered: pd.Series, time_kind: str, deltas: pd.Series) -> str | None:
    if len(ordered) < 3:
        return None
    if time_kind == "datetime":
        try:
            return pd.infer_freq(pd.DatetimeIndex(ordered))
        except ValueError:
            return None
    differences = deltas.to_numpy(dtype=float)
    if len(differences) and np.allclose(differences, differences[0]):
        return "observation_step"
    return None


def _regular_calendar_gap_count(counts: pd.Series) -> int:
    steps = pd.TimedeltaIndex(counts.index).asi8
    positive = steps[steps > 0]
    if len(positive) < 2:
        return 0
    base = int(positive.min())
    if np.any(positive % base):
        return 0
    return sum((int(delta) // base - 1) * int(count)
               for delta, count in zip(steps, counts) if delta > 0)


def _next_timestamp(
    ordered: pd.Series,
    inferred_frequency: str | None,
    time_kind: str,
    semantics: str,
    internal_gaps: int,
) -> str | None:
    if (
        not len(ordered)
        or time_kind != "datetime"
        or semantics == "observation_order"
        or inferred_frequency is None
        or internal_gaps
    ):
        return None
    try:
        next_value = pd.Timestamp(ordered.iloc[-1]) + pd.tseries.frequencies.to_offset(
            inferred_frequency
        )
    except (TypeError, ValueError):
        return None
    return _timestamp_text(next_value)


def _render_delta(value: object, time_kind: str) -> str:
    if time_kind == "datetime":
        return f"{pd.Timedelta(value).total_seconds():g}s"
    return f"{float(value):g}"


def _audit_time_value(value: object, time_kind: str) -> object:
    return _timestamp_text(pd.Timestamp(value)) if time_kind == "datetime" else float(value)


def _timestamp_text(value: pd.Timestamp) -> str:
    timestamp = pd.Timestamp(value)
    if timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize("UTC")
    else:
        timestamp = timestamp.tz_convert("UTC")
    return timestamp.isoformat().replace("+00:00", "Z")


__all__ = [
    "AuditedAnalysisInput",
    "DataQualityAudit",
    "PARSED_TIME_COLUMN",
    "PARSED_VALUE_COLUMN",
    "PreparedArmaGarchInput",
    "ROW_ID_COLUMN",
    "TimeIndexAudit",
    "audit_time_value_input",
    "dataframe_canonical_hash",
    "prepare_arma_garch_input",
]
