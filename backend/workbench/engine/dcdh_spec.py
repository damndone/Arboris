"""dCDH treatment-path input model (binary non-absorbing).

did_spec is cohort/absorbing-only (even its `status` mode raises DID_NON_ABSORBING),
so dCDH needs its own normalizer; did_spec stays untouched. v1.5.9 analysis sample =
baseline=0 units whose FIRST switch is 0->1 ("first-up switchers"); baseline=1 units
are excluded from both treatment and control with a recorded reason. After the first
0->1 a unit may switch back 1->0 and STAYS in the sample (event_time keeps counting
from the first up-switch) — the genuinely non-absorbing part.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ..contracts.model.result_versions import fit_policy
from ..data_v2 import all_zero_one, binary_paths, bounded_distinct_count, duplicate_count, panel_values


class DCDHSpecError(ValueError):
    """DCDH_* failure (bad dCDH spec) -> structured MODEL_FIT_FAILED."""


@dataclass
class TreatmentPathPanel:
    frame: pd.DataFrame          # original cols + _dcdh_* derived columns
    entity: str
    time: str
    y: str
    treatment: str
    excluded_units: list = field(default_factory=list)   # baseline=1 (with reason)
    summary: dict = field(default_factory=dict)
    method_version: int = 1


def period_step(labels, name):
    if labels.dtype.kind in "iu":
        positions = labels.to_numpy(dtype=np.uint64)
        if labels.dtype.kind == "i":
            positions = positions ^ np.uint64(1 << 63)
        spacing = np.diff(positions)
        step = int(spacing[0])
        regular = (spacing == step).all()
    else:
        periods = labels.to_numpy(dtype=float)
        step = (periods[-1] - periods[0]) / (len(periods) - 1)
        spacing = np.diff(periods)
        error = np.maximum(np.abs(np.spacing(periods[1:])), np.abs(np.spacing(periods[:-1])))
        exact = (periods == np.rint(periods)).all() or (error * 2 >= step).any()
        regular = np.isfinite(step) and (np.abs(spacing - step) <= (0 if exact else error * 2)).all()
    if not regular:
        raise DCDHSpecError(
            f"DCDH_IRREGULAR_TIME: {name} has uneven intervals. Restore missing periods or use a consecutive "
            "wave index if effects are defined by observation order.")
    return step


def normalize_treatment_path(frame, *, entity, time, y, treatment, method_version=None) -> TreatmentPathPanel:
    if method_version is None:
        method_version = 2 if fit_policy() >= 6 else 1
    if type(method_version) is not int or method_version not in (1, 2):
        raise DCDHSpecError("DCDH_METHOD_VERSION: Select a supported analysis version.")
    for label, col in (("entity", entity), ("time", time), ("outcome", y),
                       ("treatment", treatment)):
        if not col:
            raise DCDHSpecError(f"DCDH_FIELDS_MISSING: a {label} column is required.")
        if col not in frame.columns:
            raise DCDHSpecError(f"DCDH_COLUMN_NOT_FOUND: {label} column '{col}' not in data.")

    t = pd.to_numeric(frame[time], errors="coerce")
    if method_version == 2 and frame[time].dtype.kind in "OUS" and t.dtype.kind not in "iu":
        t = panel_values(frame[time])
    if bounded_distinct_count(t, limit=2) < 2:
        raise DCDHSpecError("DCDH_TOO_FEW_PERIODS: need >=2 time periods.")
    if method_version == 2:
        if frame[entity].isna().any():
            raise DCDHSpecError(f"DCDH_ENTITY_MISSING: Fill the missing {entity} identifiers first.")
        if t.isna().any() or not np.isfinite(t).all():
            at = int((t.isna() | ~np.isfinite(t)).argmax())
            raise DCDHSpecError(f"DCDH_TIME_INVALID: {time} at row {at+1} needs a finite period or a wave index.")
        wave, periods = pd.factorize(t, sort=True)
        frame = frame.assign(**{time: wave})
    d = panel_values(frame[treatment]) if method_version == 2 else pd.to_numeric(frame[treatment], errors="coerce")
    # Missing/non-numeric treatment must fail loud — a NaN here would otherwise
    # crash `.astype(int)` with an opaque IntCastingNaNError. Do NOT silently drop.
    if d.isna().any():
        if method_version == 2:
            raise DCDHSpecError(f"DCDH_TREATMENT_NA: {treatment} at input row {d.isna().argmax()+1} needs an exact 0 or 1.")
        raise DCDHSpecError(f"DCDH_TREATMENT_NA: {treatment} has missing/"
                            "non-numeric values; every (unit, period) needs a 0/1 status.")
    if not all_zero_one(d.to_numpy(copy=False)):
        raise DCDHSpecError(f"DCDH_NON_BINARY_TREATMENT: {treatment} must be 0/1 "
                            "(continuous intensity is deferred).")
    if duplicate_count(frame, [entity, time], stop_at_first=True):
        raise DCDHSpecError(f"DCDH_DUPLICATE_OBS: Resolve duplicate ({entity}, {time}) rows.")
    out = frame.copy()
    out["_dcdh_D"] = d.astype(int)

    # Per-entity derivations on the time-sorted path.
    paths = binary_paths(out[entity], out[time], out["_dcdh_D"])
    if paths is None:
        baseline, first_switch, direction, any_switch = _sorted_paths(out, entity, time)
    else:
        baseline, first_switch = paths["baseline"], paths["first_switch"]
        any_switch = first_switch.notna().any()
        direction = pd.Series(np.where(first_switch.isna(), "none", np.where(baseline == 0, "up", "down")),
                              index=paths.index)
    if not any_switch:
        raise DCDHSpecError("DCDH_NO_SWITCHERS: no unit changes treatment over time.")

    out["_dcdh_baseline"] = out[entity].map(baseline).astype(int)
    out["_dcdh_first_switch"] = out[entity].map(first_switch).astype(float)
    out["_dcdh_first_switch_direction"] = out[entity].map(direction)

    eligible = direction.index[direction == "up"]
    if len(eligible) == 0:
        raise DCDHSpecError("DCDH_NO_ELIGIBLE_UP_SWITCHERS: no baseline=0 first-up "
                            "switcher (baseline=1 / down-switch-first deferred).")

    # event_time only for eligible first-up switchers; NaN otherwise.
    is_elig = out[entity].isin(eligible)
    if method_version == 2:
        ev = wave - out["_dcdh_first_switch"]
        labels = pd.Series(periods, dtype={"i": "Int64", "u": "UInt64"}.get(t.dtype.kind))
        out["_dcdh_first_switch"] = out["_dcdh_first_switch"].map(labels)
        out[time] = t
    else:
        ev = t - out["_dcdh_first_switch"]
    out["_dcdh_event_time"] = np.where(is_elig, ev, np.nan)

    excluded_units = sorted(baseline.index[baseline == 1], key=str)
    summary = {"entity": entity, "time": time, "treatment": treatment,
               "n_eligible_switchers": len(eligible),
               "n_excluded_baseline1": len(excluded_units)}
    return TreatmentPathPanel(frame=out, entity=entity, time=time, y=y, method_version=method_version,
                              treatment=treatment, excluded_units=excluded_units,
                              summary=summary)


def _sorted_paths(out, entity, time):
    baseline: dict = {}
    first_switch: dict = {}
    direction: dict = {}
    any_switch = False
    for ent, grp in out.groupby(entity):
        g = grp.assign(_t=pd.to_numeric(grp[time], errors="coerce")).sort_values("_t")
        dd = g["_dcdh_D"].to_numpy()
        tt = g["_t"].to_numpy()
        baseline[ent] = int(dd[0])
        diff = np.diff(dd)
        idx = np.flatnonzero(diff != 0)
        if idx.size == 0:
            first_switch[ent] = np.nan
            direction[ent] = "none"
        else:
            any_switch = True
            j = int(idx[0])
            first_switch[ent] = float(tt[j + 1])
            direction[ent] = "up" if diff[j] > 0 else "down"
    return pd.Series(baseline), pd.Series(first_switch), pd.Series(direction), any_switch
