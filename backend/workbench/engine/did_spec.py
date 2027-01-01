from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..contracts.model.result_versions import fit_policy
from ..data_v2 import (all_finite, all_zero_one, binary_paths, bounded_distinct_count, checked_numbers,
                       duplicate_count, first_inexact_integer, group_variation, panel_values)

# Sentinel values that mark a never-treated unit in a user-supplied cohort column.
_NEVER_SENTINELS = {0, "0", "", "never", "Never", "NA", "NaN", "inf"}


class DIDSpecError(ValueError):
    """Raised when a DID specification is invalid. Carries a DID_*-prefixed
    message so the estimation failure path surfaces it as a structured
    MODEL_FIT_FAILED (same mechanism as IVSpecError)."""


@dataclass
class NormalizedDID:
    """Canonical cohort table + spec summary. Downstream ATT / event-study /
    parallel-trends / Goodman-Bacon consume ONLY this."""
    frame: pd.DataFrame          # original cols + _did_cohort, _did_D, _did_event_time
    entity: str
    time: str
    y: str
    summary: dict


def _coerce_cohort_value(v):
    """Map a user cohort cell to a float period or NaN (never-treated).

    Non-positive cohorts (<= 0) are treated as never-treated to match the
    Goodman-Bacon sentinel convention (goodman_bacon.py: ``cohort <= 0`` => U).
    """
    if pd.isna(v) or v in _NEVER_SENTINELS:
        return np.nan
    try:
        f = float(v)
    except (TypeError, ValueError):
        return np.nan
    if np.isinf(f) or f <= 0:
        return np.nan
    return f


def _check_partition(y, time, entity, role_cols: dict):
    seen = {entity: "entity", time: "time"}
    for role, col in role_cols.items():
        if not col:
            continue
        if col == y:
            raise DIDSpecError(
                f"DID_INVALID_PARTITION: '{col}' is the dependent variable and "
                f"cannot also be the {role} column."
            )
        if col in seen:
            raise DIDSpecError(
                f"DID_INVALID_PARTITION: '{col}' appears as both {seen[col]} and "
                f"{role}; each column has exactly one role."
            )
        seen[col] = role


def verified_periods(column, *, cohort=False):
    """Numeric periods common to exposure, event time and the analysis grid."""
    if column.dtype.kind in "iu":
        at = first_inexact_integer(column, column.isna())
        if at is None and (cohort or not column.hasnans):
            return column
        if at is None:
            at = int(column.isna().argmax())
    else:
        numeric = panel_values(column, cohort=cohort) if column.dtype.kind in "OUS" else checked_numbers(column)
        finite = np.isfinite(numeric.to_numpy(dtype=float, na_value=np.nan))
        invalid = ~finite
        if cohort:
            invalid &= ~(column.isna() | column.isin(_NEVER_SENTINELS) | numeric.eq(np.inf).fillna(False)).to_numpy(dtype=bool)
        if not invalid.any():
            return numeric.where(finite) if cohort else numeric
        if not cohort and numeric.isna().all():
            raise DIDSpecError(f"DID_TIME_NOT_NUMERIC: '{column.name}' needs numeric periods. Use an exact wave index.")
        at = int(invalid.argmax())
    raise DIDSpecError(
        f"DID_INVALID_PANEL: '{column.name}' at input row {at + 1} is not a representable period. "
        "Correct the value or use a common, exactly representable wave index for time and adoption."
        + (" Use 0 for never treated." if cohort else "")
    )


def validate_did_spec(
    frame: pd.DataFrame, *, mode: str, entity: str, time: str, y: str,
    cohort: str | None = None, treat: str | None = None, post: str | None = None,
    status: str | None = None,
) -> dict:
    """Refuse an unusable specification; returns the cohort of each entity, so callers need not rebuild it."""
    cohorts, _, _, _ = _validated_panel(frame, mode, entity, time, y, cohort, treat, post, status, for_fit=True)
    return cohorts


def _validated_panel(frame, mode, entity, time, y, cohort, treat, post, status, *, for_fit):
    if mode not in {"cohort", "two_by_two", "status"}:
        raise DIDSpecError(f"DID_BAD_MODE: unknown mode '{mode}'.")
    for label, col in (("entity", entity), ("time", time)):
        if not col:
            raise DIDSpecError(f"DID_FIELDS_MISSING: a {label} column is required.")
        if col not in frame.columns:
            raise DIDSpecError(f"DID_COLUMN_NOT_FOUND: {label} column '{col}' not in data.")
    required = {"cohort": ["cohort"], "two_by_two": ["treat", "post"],
                "status": ["status"]}[mode]
    role_vals = {"cohort": cohort, "treat": treat, "post": post, "status": status}
    for r in required:
        col = role_vals[r]
        if not col:
            raise DIDSpecError(f"DID_FIELDS_MISSING: mode '{mode}' requires a {r} column.")
        if col not in frame.columns:
            raise DIDSpecError(f"DID_COLUMN_NOT_FOUND: {r} column '{col}' not in data.")
    _check_partition(y, time, entity,
                     {"cohort": cohort, "treat": treat, "post": post, "status": status})
    # Coerce the time column to numeric ONCE; downstream comparisons (.min(),
    # not-yet-treated) must use a numeric series so a string time column raises a
    # structured DID_ error instead of a raw TypeError.
    strict = for_fit and fit_policy() >= 6
    t_numeric = verified_periods(frame[time]) if strict else pd.to_numeric(frame[time], errors="coerce")
    periods = bounded_distinct_count(t_numeric, limit=2)
    if periods == 0:
        raise DIDSpecError(
            "DID_TIME_NOT_NUMERIC: the time column could not be interpreted as "
            "numeric periods."
        )
    if periods < 2:
        raise DIDSpecError(
            "DID_TOO_FEW_PERIODS: DID requires at least 2 distinct time periods."
        )
    if strict:
        if frame[entity].hasnans:
            raise DIDSpecError(
                f"DID_INVALID_PANEL: '{entity}' is missing at row {frame[entity].isna().argmax() + 1}. "
                "Complete the unit identifiers first."
            )
        if frame[time].dtype.kind in "OUS":
            frame = frame.assign(**{time: t_numeric})
        if mode == "cohort":
            verified_periods(frame[cohort], cohort=True)
        elif mode == "status":
            _indicator(frame[status])
    if duplicate_count(frame, [entity, time], stop_at_first=True):
        raise DIDSpecError(
            "DID_DUPLICATE_OBS: duplicate (entity, time) observations found; the "
            "panel must have one row per unit-period."
        )
    # Build the cohort series for the comparison-group check (cheap; reused logic).
    cohort_by_entity = _cohort_series(frame, mode=mode, entity=entity, time=time, t_numeric=t_numeric,
                                      cohort=cohort, treat=treat, post=post, status=status)
    dates = np.fromiter(cohort_by_entity.values(), dtype=float, count=len(cohort_by_entity))
    never = int(np.count_nonzero(np.isnan(dates)))
    if never == len(dates):
        raise DIDSpecError("DID_NO_TREATED_UNITS: no treated unit found.")
    if not (never or float(dates.max()) > t_numeric.min()):
        raise DIDSpecError(
            "DID_NO_COMPARISON_GROUP: need at least one never-treated or "
            "not-yet-treated unit to form a comparison group."
        )
    return cohort_by_entity, t_numeric, dates, never


def _indicator(column: pd.Series) -> np.ndarray:
    numeric = panel_values(column) if fit_policy() >= 6 else pd.to_numeric(column, errors="coerce")
    if pd.api.types.is_complex_dtype(numeric):
        raise DIDSpecError(f"DID_INVALID_INDICATOR: '{column.name}' requires real 0 or 1 values.")
    values = numeric.to_numpy(dtype=float, na_value=np.nan)
    if not all_zero_one(values):
        row = int(np.argmax((values != 0) & (values != 1))) + 1
        raise DIDSpecError(
            f"DID_INVALID_INDICATOR: '{column.name}' requires 0 or 1 in every row. Check input row {row}."
        )
    return values


def _common_adoption(entities: pd.Series, periods: pd.Series, group: pd.Series, post: pd.Series) -> dict:
    if (entities.hasnans or pd.api.types.is_complex_dtype(periods)
            or not all_finite(periods.to_numpy(dtype=float, na_value=np.nan))):
        raise DIDSpecError(
            f"DID_INVALID_PANEL: check missing '{entities.name}' or non-finite '{periods.name}' before assigning exposure."
        )
    after = _indicator(post) == 1
    if not after.any():
        raise DIDSpecError(f"DID_NO_POST_PERIOD: '{post.name}' needs at least one post-treatment period.")
    if after.all():
        raise DIDSpecError(f"DID_NO_PRE_PERIOD: '{post.name}' needs at least one pre-treatment period.")
    first_post = float(periods[after].min())
    conflict = (periods >= first_post).to_numpy() != after
    if conflict.any():
        raise DIDSpecError(
            f"DID_INCONSISTENT_POST: '{post.name}' conflicts at input row {conflict.argmax() + 1}. "
            "All units must switch from 0 to 1 at the same date. Check the period binding or specify staggered adoption."
        )
    treated = pd.Series(_indicator(group), index=entities.index, copy=False)
    profile = group_variation(entities, treated, sort=True)
    if profile is None:
        bounds = treated.groupby(entities, observed=True).agg(["min", "max"])
        assignment = bounds["min"]
        changed = (assignment != bounds["max"]).to_numpy()
    else:
        levels, positions, _, variation = profile
        assignment = pd.Series(treated.to_numpy()[positions], index=levels, copy=False)
        changed = variation[0]
    if changed.any():
        unit = assignment.index[changed.argmax()]
        start = entities.eq(unit).argmax() + 1
        raise DIDSpecError(
            f"DID_INCONSISTENT_GROUP: '{group.name}' varies for the unit first seen at input row {start}. "
            "Bind a fixed group indicator or use status mode for time-varying absorbing treatment."
        )
    if assignment.all():
        raise DIDSpecError(f"DID_NO_COMPARISON_GROUP: '{group.name}' needs a control unit for common adoption.")
    return pd.Series(np.where(assignment, first_post, np.nan), index=assignment.index).to_dict()


def _cohort_series(frame, *, mode, entity, time, cohort, treat, post, status, t_numeric=None) -> dict:
    """Return {entity_value: cohort_period or NaN}. Pure helper shared by
    validate + normalize."""
    # One pass per column instead of one pandas group per entity: a 100,000-unit panel
    # spent 18 s here. Entities in sorted order, as groupby gives them; the first bad one is named.
    entities = frame[entity]
    if mode == "cohort":
        profile = group_variation(entities, frame[cohort], sort=True)
        if profile is None:
            distinct = frame.groupby(entity)[cohort].nunique(dropna=False)
            bad = distinct.index[distinct > 1]
        else:
            levels, positions, _, changed = profile
            bad = levels[changed[0]]
        if len(bad):
            raise DIDSpecError(
                f"DID_INCONSISTENT_COHORT: entity '{bad[0]}' has more than one "
                f"first-treatment value."
            )
        if profile is not None:
            return dict(zip(levels, map(_coerce_cohort_value, frame[cohort].iloc[positions]), strict=True))
        first = frame.loc[entities.notna(), [entity, cohort]].drop_duplicates(entity).set_index(entity)[cohort]
        return {ent: _coerce_cohort_value(value) for ent, value in first.reindex(distinct.index).items()}
    if t_numeric is None:
        t_numeric = pd.to_numeric(frame[time], errors="coerce")
    if mode == "two_by_two":
        return _common_adoption(entities, t_numeric, frame[treat], frame[post])
    if mode == "status":
        states = frame[status].astype(float)
        paths = binary_paths(entities, frame[time], states)
        if paths is not None:
            turned_off = paths["turned_off"].astype(bool)
            first_on = paths["first_on"]
        else:
            rows = pd.DataFrame({"entity": entities, "time": t_numeric, "status": states})
            rows = rows.sort_values(["entity", "time"], kind="stable", na_position="last")
            turned_off = (rows.groupby("entity")["status"].diff() < 0).groupby(rows["entity"]).any()
            first_on = rows["time"].where(rows["status"] == 1).groupby(rows["entity"]).min()
        if turned_off.any():
            raise DIDSpecError(
                f"DID_NON_ABSORBING: treatment for unit '{turned_off[turned_off].index[0]}' turns off after "
                f"turning on; status mode requires absorbing treatment."
            )
        return {ent: float(value) for ent, value in first_on.items()}
    return {}


def normalize_did_input(
    frame: pd.DataFrame, *, mode: str, entity: str, time: str, y: str,
    cohort: str | None = None, treat: str | None = None, post: str | None = None,
    status: str | None = None, for_fit: bool = False,
) -> NormalizedDID:
    cohort_by_entity, t, dates, never = _validated_panel(
        frame, mode, entity, time, y, cohort, treat, post, status, for_fit=for_fit
    )
    summary = {
        "entity": entity, "time": time, "cohort": "_did_cohort",
        "n_treated_units": len(dates) - never,
        "n_never_treated": never,
        "staggered": bounded_distinct_count(pd.Series(dates, copy=False), limit=2) > 1,
        "mode": mode,
    }
    del dates
    out = frame.copy()
    if for_fit and fit_policy() >= 6 and frame[time].dtype.kind in "OUS":
        out[time] = t
    out["_did_cohort"] = out[entity].map(cohort_by_entity).astype(float)
    del cohort_by_entity
    out["_did_D"] = ((t >= out["_did_cohort"]) & out["_did_cohort"].notna()).astype(int)
    out["_did_event_time"] = (t - out["_did_cohort"])
    out.loc[out["_did_cohort"].isna(), "_did_event_time"] = np.nan
    return NormalizedDID(frame=out, entity=entity, time=time, y=y, summary=summary)
