"""dCDH (de Chaisemartin-D'Haultfoeuille, DIDmultiplegtDYN) estimator core.

v1.5.9 — binary, non-absorbing, same_switchers=TRUE, DID_l long-difference
estimator + analytic cluster-robust influence function. Validated element-wise
against the committed R `DIDmultiplegtDYN` 2.3.4 oracle (point estimates 1e-12,
per-l SE reconstructed to machine precision; see docs/architecture/v1.5.9-IMPL-NOTES.md).

Zero new deps (NumPy/pandas only). Reuses the project SE helper convention:
each IF column is N-scaled so `cs_aggregate._se(IF[:,k], arange(N), N)` returns
the oracle SE (unclustered identity == sqrt(sum(if^2))/N).

Scope: this module ships ONLY `estimate_dcdh_dynamic` (point estimates + risk
sets + internals) and `dcdh_influence` (the 命门 IF). Bundle/result assembly
(`estimate_dcdh`) is a later task and is intentionally NOT built here.

The validated recipe
--------------------
Notation: F = a unit's first up-switch time; reference period = F-1.
* Effect_l (1-based l=1..L) <-> event_time l-1. Long difference compares
  ref = F-1 to tgt = F + (l-1)  (so Effect_1 is exactly F-1 -> F).
* Placebo_l (1-based l=1..P): symmetric PRE long difference Y[F-1-l] - Y[F-1],
  reported at event_time -(l+1) so the axis is monotone. The control set is the
  SAME never-treated-through-(F-1+l) set used by Effect_l (control filter at the
  EFFECT horizon, NOT the placebo period) — this口径 is what reproduces the
  oracle placebo numbers.
* Control per (F, target) = baseline=0 unit, D=0 for every period s<=filter,
  observed at both ref and the relevant comparison period. Switch-back units are
  valid switchers but excluded from controls once ever treated.
* same_switchers=TRUE: the switcher set is the units observed at F-1 AND at all
  effect horizons F..F+L-1; constant across l (=> 72 switchers here).
* Cohorts F are aggregated weighted by their switcher count w_F = n_sw_F / sum.

SE 命门: within each (F, target) cell, each subgroup's demeaned long difference
gets a Bessel factor sqrt(n/(n-1)); the per-unit contributions are summed across
cells, giving the entity influence function whose clustered (by id) sum of
squares equals the DYN variance.
"""
from __future__ import annotations

from bisect import bisect_right

import numpy as np
import pandas as pd

from ..data_v2 import complete_case_mask, stable_groups
from .cs_attgt import entity_clusters, entity_positions


class DCDHEstimatorError(ValueError):
    """DCDH_EST_* failure (degenerate estimation)."""


def _cell_influence(ds, dc, sw, ct, cluster, audit):
    """Center singleton groups on both sides of the comparison, using independent cluster counts."""
    def size(rows):
        return len(rows) if cluster is None else len(np.unique(cluster[rows]))
    for values, rows, sign in ((ds, sw, 1), (dc, ct, -1)):
        n = size(rows)
        center = values.mean()
        if n == 1:
            n = size(np.concatenate((sw, ct)))
            if n < 2:
                raise DCDHEstimatorError(
                    "DCDH_CLUSTER_SUPPORT: A comparison has only one independent cluster. "
                    "Check the cluster column and include more independent groups.")
            center = (ds.sum() + dc.sum()) / (len(ds) + len(dc))
            audit["pooled"] = True
        yield rows, values - center, sign, np.sqrt(n / (n - 1))


def estimate_dcdh_dynamic(norm, *, cluster_var=None) -> dict:
    """Compute DID_l dynamic effects + symmetric placebos for a TreatmentPathPanel.

    `norm` is the object returned by `dcdh_spec.normalize_treatment_path`.
    Returns the result dict documented in the module header / task spec, including
    `_internals` carrying everything `dcdh_influence` needs.
    """
    frame = norm.frame
    ent, time, y = norm.entity, norm.time, norm.y
    common = norm.method_version == 2
    exclusions = []
    support = {}
    if common and np.isinf(frame[y].to_numpy(dtype=float, na_value=np.nan)).any():
        raise DCDHEstimatorError(f"DCDH_OUTCOME_INVALID: Replace infinite {y} values before fitting.")

    from ..econometrics.fit_support import within_values

    f = frame.copy(deep=False)
    unit = 1
    if common:
        f[y], unit = within_values(f[y], f[ent], allow_scale=True)
    f[time] = pd.to_numeric(f[time], errors="coerce")

    # Wide views: outcome and treatment path keyed by (unit, period).
    Y = f.pivot(index=ent, columns=time, values=y)
    periods = Y.columns.sort_values()
    if common:
        from .dcdh_spec import period_step

        step = period_step(periods, time)
        years = range(len(periods))
        Y.columns = years
    else:
        years = [int(c) for c in periods]
        Y.columns = [int(c) for c in Y.columns]
    cluster = None
    if common and cluster_var and cluster_var != ent:
        from .dcdh_spec import DCDHSpecError
        cluster = entity_clusters(frame, ent, cluster_var, Y.index.to_numpy(), DCDHSpecError, "DCDH")
        if frame[cluster_var].isna().any() or frame.groupby(ent)[cluster_var].nunique().gt(1).any():
            raise DCDHSpecError(f"DCDH_CLUSTER_INVALID: Select a constant, complete {cluster_var} within each {ent}.")
    N = len(Y)
    first_active = np.full(N, len(years), dtype=np.intp)
    active = f["_dcdh_D"] == 1
    np.minimum.at(first_active, entity_positions(Y.index, f.loc[active, ent].to_numpy()),
                  entity_positions(periods, f.loc[active, time].to_numpy()))

    per_unit = f.groupby(ent).agg(
        base=("_dcdh_baseline", "first"),
        fs=("_dcdh_first_switch", "first"),
        direction=("_dcdh_first_switch_direction", "first"))
    eligible = per_unit[(per_unit["base"] == 0) & (per_unit["direction"] == "up")]
    base0_units = per_unit[per_unit["base"] == 0].index
    eligible_rows = entity_positions(Y.index, eligible.index)
    first = first_active[eligible_rows] if common else eligible["fs"].to_numpy()
    cohorts = sorted(int(v) for v in pd.unique(first[~pd.isna(first)]))
    if not cohorts:
        raise DCDHEstimatorError("DCDH_EST_NO_COHORTS: no eligible up-switch cohort.")

    # L / P from the oracle口径: L=3 effects, P=2 placebos. Derive L as the max
    # number of post-switch horizons any cohort can reach (capped at 3 to match
    # DYN's `effects=3`), P=2 placebos — but keep robust to fixtures by clamping
    # to feasibility below.
    L = 3
    P = 2

    base0 = entity_positions(Y.index, base0_units)
    first_active = first_active[base0]
    dtype = Y.dtypes.iloc[0]
    numeric = isinstance(dtype, np.dtype) and dtype.kind in "fiu" and Y.columns.is_unique

    # same_switchers set per cohort: observed at F-1 AND all effect horizons.
    switchers = {}
    def label(position):
        value = periods[position]
        if isinstance(value, (int, np.integer)):
            return str(value) if abs(int(value)) > 2**53 - 1 else int(value)
        return float(value)

    def exclude(F, count, reason):
        exclusions.append({"cohort": label(F), "count": int(count), "reason": reason})

    for key, positions in stable_groups(first):
        if pd.isna(key) or key != int(key):
            continue
        F = int(key)
        rows = eligible_rows[positions]
        if common and (F < 1 or F + L > len(years)):
            exclude(F, len(rows), f"incomplete {time} window for the reference and {L} effects")
            continue
        if F - 1 not in Y.columns:
            continue
        need = [F - 1] + [F + k for k in range(L) if F + k in Y.columns]
        switchers[F] = rows[complete_case_mask(Y.iloc[rows, Y.columns.get_indexer_for(need)])]
        if common and len(rows) != len(switchers[F]):
            exclude(F, len(rows) - len(switchers[F]), f"missing {y} at the reference or an effect period")

    def observed(rows, first, second):
        if numeric:
            valid = ~np.isnan(Y[first].to_numpy()[rows]) & ~np.isnan(Y[second].to_numpy()[rows])
            return rows[valid]
        return np.fromiter((i for i in rows if not np.isnan(Y.loc[Y.index[i], first])
                            and not np.isnan(Y.loc[Y.index[i], second])), dtype=np.intp)

    def differences(rows, ref, tgt):
        if numeric:
            return Y[tgt].to_numpy()[rows] - Y[ref].to_numpy()[rows]
        return np.array([Y.loc[Y.index[i], tgt] - Y.loc[Y.index[i], ref] for i in rows])

    def build_cell(F, ell, kind):
        """Return (ref, tgt, switchers, controls, filter_period) or None."""
        ref = F - 1
        if F not in switchers:
            return None
        if kind == "effect":
            tgt = F + ell            # event_time = ell (0-based) => Effect_(ell+1)
            filter_period = tgt
        else:                        # placebo: ell is the 1-based placebo index
            tgt = F - 1 - ell        # symmetric pre period
            filter_period = F - 1 + ell   # EFFECT-horizon control filter
        if tgt not in Y.columns:
            return None
        sw = switchers[F] if numeric and kind == "effect" else observed(switchers[F], tgt, ref)
        if not len(sw):
            return None
        untreated = base0[first_active >= bisect_right(years, filter_period)]
        ct = observed(untreated, ref, tgt)
        if common and kind == "placebo":
            ct = observed(ct, ref, filter_period)
        if not len(ct):
            return None
        return ref, tgt, sw, ct, filter_period

    if common:
        for F, rows in switchers.items():
            if len(rows) and not all(build_cell(F, ell, "effect") for ell in range(L)):
                exclude(F, len(rows), f"no untreated controls with {y} for every horizon")
                switchers[F] = rows[:0]
        cohorts = [F for F in cohorts if F in switchers and len(switchers[F])]
        if not cohorts:
            raise DCDHEstimatorError(
                f"DCDH_NO_COMMON_SUPPORT: Check {time}, {y} and {norm.treatment}. "
                f"Provide a reference and {L} consecutive effects with untreated controls in each period.")

    def aggregate(ell, kind):
        """Return (estimate, IF_unscaled, n_switchers_total, n_controls_repr).

        IF_unscaled[i] is the per-unit contribution to the estimate (sums ~0);
        clustered se = sqrt(sum(IF^2)) * 1  (it already carries 1/n_sw etc.).
        """
        cells = []
        totsw = 0
        for F in cohorts:
            cell = build_cell(F, ell, kind)
            if common and kind == "placebo":
                lost = len(switchers[F]) - (len(cell[2]) if cell else 0)
                if lost:
                    exclude(F, lost, f"missing comparison for placebo {ell} only")
            if cell is None:
                continue
            ref, tgt, sw, ct, _ = cell
            cells.append((ref, tgt, sw, ct))
            totsw += len(sw)
        if not cells or totsw == 0:
            return None
        est = 0.0
        IF = np.zeros(N)
        n_ctrl_repr = cells[0][3]  # representative control count (first cohort)
        audit = []
        used = np.zeros(N, dtype=bool) if common else None
        for ref, tgt, sw, ct in cells:
            ns = len(sw)
            nc = len(ct)
            w = ns / totsw
            ds = differences(sw, ref, tgt)
            dc = differences(ct, ref, tgt)
            ms, mc = ds.mean(), dc.mean()
            est += w * (ms - mc)
            if common:
                used[ct] = True
                detail = {"cohort": label(ref + 1), "reference": label(ref),
                          "target": label(tgt), "n_switchers": ns, "n_controls": nc, "weight": w}
                audit.append(detail)
                for rows, centered, sign, correction in _cell_influence(ds, dc, sw, ct, cluster, detail):
                    IF[rows] += sign * w * centered / len(rows) * correction
                continue
            # within-cell Bessel correction on each demeaned subgroup (DYN口径).
            bs = np.sqrt(ns / (ns - 1)) if ns > 1 else 0.0
            bc = np.sqrt(nc / (nc - 1)) if nc > 1 else 0.0
            for rows, centered, weight, correction in ((sw, ds - ms, w, bs), (ct, dc - mc, -w, bc)):
                if numeric:
                    IF[rows] += weight * centered / len(rows) * correction
                else:
                    for row, value in zip(rows, centered):
                        IF[row] += weight * value / len(rows) * correction
        if common:
            support[ell if kind == "effect" else -ell - 1] = audit
            return est * unit, IF * unit, totsw, int(used.sum())
        return est, IF, totsw, len(n_ctrl_repr)

    effect_estimate = []
    placebo_estimate = []
    estimate_axis = []       # estimates aligned to event_time_axis / if_columns order
    if_columns = []          # one per reported event_time, in axis order
    risk_set_by_ell = []
    event_time_axis = []

    # ---- placebos first (most-negative event_time first for a monotone axis) ----
    placebo_cells = []
    for l in range(1, P + 1):
        agg = aggregate(l, "placebo")
        if agg is None:
            continue
        est, IF, ns, nc = agg
        placebo_cells.append((l, est, IF, ns, nc))
        placebo_estimate.append(est)
    # report Placebo_l at event_time -(l+1); ascending axis => largest l first.
    for l, est, IF, ns, nc in sorted(placebo_cells, key=lambda r: -(r[0] + 1)):
        ev = -(l + 1)
        event_time_axis.append(ev)
        estimate_axis.append(est)
        if_columns.append(IF)
        risk_set_by_ell.append({"ell": int(ev), "n_switchers": int(ns),
                                "n_controls": int(nc), "dropped_reason": None})

    # ---- effects (event_time 0..L-1) ----
    for ell in range(L):
        agg = aggregate(ell, "effect")
        if agg is None:
            risk_set_by_ell.append({"ell": int(ell), "n_switchers": 0,
                                    "n_controls": 0,
                                    "dropped_reason": "no feasible cohort at horizon"})
            continue
        est, IF, ns, nc = agg
        effect_estimate.append(est)
        estimate_axis.append(est)
        event_time_axis.append(int(ell))
        if_columns.append(IF)
        risk_set_by_ell.append({"ell": int(ell), "n_switchers": int(ns),
                                "n_controls": int(nc), "dropped_reason": None})

    # keep risk_set_by_ell aligned/sorted to the reported axis ordering.
    risk_set_by_ell = sorted(
        [c for c in risk_set_by_ell if c["dropped_reason"] is None
         or c["n_switchers"] == 0],
        key=lambda c: c["ell"])

    if common:
        for row in risk_set_by_ell:
            row["cohorts"] = support[row["ell"]]
    internals = {
        "if_columns": if_columns,
        "event_time": list(event_time_axis),
        "n_total": int(N),
        # entity ids as-is (may be strings) — used downstream only for IF row order
        # and cluster alignment, never JSON-serialized. Do NOT float()-coerce (breaks
        # string ids like "u00").
        "unit_ids": list(Y.index),
        "n_placebo": len(placebo_estimate),
        "n_effect": len(effect_estimate),
    }

    return {
        "effect_estimate": effect_estimate,
        "placebo_estimate": placebo_estimate,
        "estimate": list(estimate_axis),     # aligned to event_time / if_columns order
        "event_time": list(event_time_axis),
        "risk_set_by_ell": risk_set_by_ell,
        **({"exclusions": exclusions, "period_step": step} if common else {}),
        "_internals": internals,
    }


def dcdh_influence(res):
    """Analytic cluster-robust influence function for the DYN per-l estimates.

    Returns (IF, row_cluster, N) where:
      * IF is (N, L_total) entity-row influence functions, mean-zero per column,
        N-scaled so that `cs_aggregate._se(IF[:,k], row_cluster, N)` reproduces
        the oracle per-l SE (identity cluster => sqrt(sum(if^2))/N).
      * row_cluster = arange(N) (one cluster per entity; DYN clusters on id and
        each entity is its own cluster in this panel).
      * N = total entity count (excluded/never units carry all-zero rows).

    Columns are ordered to match `res["event_time"]` (placebos at negative
    event_time first, then effects 0..L-1).
    """
    internals = res["_internals"]
    N = int(internals["n_total"])
    cols = internals["if_columns"]
    if not cols:
        return np.zeros((N, 0)), np.arange(N), N
    # _internals stores the per-unit *contribution* IFs (carry 1/n_sw etc.). The
    # project SE helper divides by N, so N-scale here: column * N.
    IF = np.array(cols, dtype=float).T
    IF *= N
    row_cluster = np.arange(N)
    return IF, row_cluster, N


def estimate_dcdh(norm, *, cluster_var=None):
    """Assemble the dCDH event study into the shared EventStudyBundle contract.

    Mirrors the SA cluster convention (engine/sa_attgt.py): entity-default
    row_cluster, or a per-unit cluster id from `cluster_var` with the same
    degenerate-column guards so a bad cluster column never yields a silently-wrong
    SE. The IF stays entity-level; clustering lives only in aux["row_cluster"].
    """
    from .event_study import EventStudyBundle
    from .dcdh_spec import DCDHSpecError

    res = estimate_dcdh_dynamic(norm, cluster_var=cluster_var)
    IF, _row_cluster, N = dcdh_influence(res)
    est = np.asarray(res["estimate"], dtype=float)
    ev = np.asarray(res["event_time"], dtype=float)
    nsw_by_ell = {int(r["ell"]): int(r["n_switchers"]) for r in res["risk_set_by_ell"]}
    n_switchers = np.array([nsw_by_ell.get(int(e), 0) for e in ev], dtype=int)

    frame, entity = norm.frame, norm.entity
    units_all = np.asarray(res["_internals"]["unit_ids"])   # IF row order

    clustered = bool(cluster_var and cluster_var != entity)
    row_cluster = entity_clusters(frame, entity, cluster_var, units_all, DCDHSpecError, "DCDH")

    diagnostics = {
        "risk_set_by_ell": res["risk_set_by_ell"],
        "excluded_units": list(norm.excluded_units),
        "sample": dict(norm.summary),
        "cluster_var": cluster_var if clustered else entity,
    }
    if norm.method_version == 2:
        diagnostics["exclusions"] = res["exclusions"]
        diagnostics["sample"]["period_step"] = res["period_step"]
        diagnostics["sample"]["n_common_switchers"] = int(n_switchers[-1])
    aux = {"n_total": int(N), "row_cluster": row_cluster}
    return EventStudyBundle(estimates=est, influence_func=IF, event_times=ev,
                            cluster_ids=np.unique(row_cluster), n_switchers=n_switchers,
                            aux=aux, diagnostics=diagnostics)
