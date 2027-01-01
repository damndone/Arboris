from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import statsmodels.api as sm

from ..data_v2 import borrow_design_columns, finite_labels, group_slices, group_variation


class CSSpecError(ValueError):
    """CS_*-prefixed failure → structured MODEL_FIT_FAILED (v1.5.5.1 convention)."""


# DRDID's control-side propensity-score trim threshold (`trim.level` default in
# DRDID 1.3.0): a comparison unit with ps >= this gets ZERO weight in BOTH the
# point estimate and the influence function. Treated units use a 1.01 cutoff
# (i.e. never trimmed). Keep this as the single trim threshold for the whole cell.
CS_PS_TRIM = 0.995
CS_CONTROL_GROUP_VALUES = ("never", "not_yet")
CS_EST_METHOD_VALUES = ("dr", "ipw", "reg")
CS_BASE_PERIOD_VALUES = ("varying", "universal")


@dataclass
class EffectEstimateBundle:
    estimates: np.ndarray                 # (K,)
    influence_func: np.ndarray            # (N, K) ENTITY rows, mean-zero columns
    cluster_ids: np.ndarray               # (n_clusters,) descriptive only
    cell_metadata: list[dict]             # K records
    weights: dict                         # cohort sizes n_g, shares p̂_g
    vcov_config: dict
    diagnostics: dict = field(default_factory=dict)
    # aux carries data the aggregation influence functions (Task 8) need but that is
    # not part of the per-cell estimate contract:
    #   "n_total":   N = number of independent sampling units = inffunc row count
    #                (entities; equals len(cluster_ids) when unclustered). R's aggte
    #                cohort share pg = mean(weights.ind*(gvar==g)) divides n_g by THIS.
    #   "row_cohort": (N,) entity-level cohort of each IF row (0 = never-treated),
    #                aligned to the pre-cluster entity order; used to build R's `wif`
    #                centered weight-indicator matrix.
    #   "row_cluster": (N,) cluster id of each entity row (== entity id when
    #                unclustered) so the aggregated, individual-level IF can be summed
    #                within clusters before the SE (R does wif/get_agg_inf_func at the
    #                individual level, then getSE clusters via rowsum).
    aux: dict = field(default_factory=dict)


def comparison_mask(cohort: pd.Series, *, g: float, t: float, base_t: float,
                    control_group: str, anticipation: int) -> pd.Series:
    """Boolean mask over the entity-indexed cohort series selecting clean controls
    for cell (g,t). never-treated always qualify; already-treated always excluded.

    `g` (the treated cohort) is reserved in the signature for later tasks; the
    current clean-control rule keys off `t`/`base_t` only."""
    safe_until = max(t, base_t)
    # Never-treated sentinel = non-finite cohort. `did_spec.normalize_did_input`
    # encodes never-treated as float NaN, while the tests build it via
    # `.replace(0, np.inf)`. `~np.isfinite(...)` catches BOTH NaN and inf, so the
    # mask is robust to either convention — do not "fix" this to an == check.
    never = ~np.isfinite(cohort)
    if control_group == CS_CONTROL_GROUP_VALUES[0]:
        return never
    if control_group == CS_CONTROL_GROUP_VALUES[1]:
        return never | (cohort > safe_until + anticipation)
    raise CSSpecError(f"CS_BAD_CONTROL_GROUP: '{control_group}'")


def effective_treatment_start(*, g: float, anticipation: int) -> float:
    """First period where cohort `g` is treated, shifted earlier by `anticipation`."""
    return g - anticipation


def reference_period(*, g: float, anticipation: int) -> float:
    """The last clean pre-period for cohort `g` (one period before effective start)."""
    return g - 1 - anticipation


def base_period_for(*, g: float, t: float, base_period: str, anticipation: int) -> float:
    """Base period to difference cell (g,t) against. Post periods (t ≥ effective start)
    always use the reference period; pre periods use t−1 under "varying" or the fixed
    reference period under "universal"."""
    ref = reference_period(g=g, anticipation=anticipation)
    if t >= effective_treatment_start(g=g, anticipation=anticipation):
        return ref
    if base_period == CS_BASE_PERIOD_VALUES[1]:
        return ref
    if base_period == CS_BASE_PERIOD_VALUES[0]:
        return t - 1
    raise CSSpecError(f"CS_BAD_BASE_PERIOD: '{base_period}'")


def cell_influence_function(cell: dict, *, est_method: str) -> np.ndarray:
    """Observation-level influence function for one (g,t) cell, row-aligned on
    `cell["_units"]`. Faithful port of DRDID 1.3.0 panel estimators:
      dr  → DRDID:::drdid_panel        (PS-correction + WLS/OR-correction)
      ipw → DRDID:::std_ipw_did_panel  (PS-correction only)
      reg → DRDID:::reg_did_panel      (OLS/OR-correction only)
    DRDID normalizes i.weights by their mean (here all 1 → no-op) and applies
    trimming `trim.ps`: control units kept iff ps < 0.995. Returns att.inf.func
    (the same array DRDID would, with se = sqrt(mean(inf^2)/n))."""
    if not cell.get("valid", False):
        raise CSSpecError("CS_INVALID_CELL_NO_IF: cannot compute influence function for an invalid cell")
    D = np.asarray(cell["_D"], dtype=float)
    dY = np.asarray(cell["_dY"], dtype=float)
    X = np.asarray(cell["_X"], dtype=float)
    ps = np.asarray(cell["_ps"], dtype=float)
    out_delta = np.asarray(cell["_mhat"], dtype=float)
    n = D.shape[0]
    iw = np.ones(n)  # i.weights, already mean-normalized to 1

    # DRDID `trim.ps` 0/1 weight — consume the SINGLE SOURCE OF TRUTH computed and
    # applied by att_gt_cell (`_trim`), so the IF and the point estimate share one
    # effective sample. There is exactly one trim computation (in att_gt_cell); we do
    # NOT recompute it here — that would be a second copy of the rule.
    if cell.get("_trim") is None:
        raise CSSpecError("CS_MISSING_TRIM: intermediates predate the trim contract")
    trim_ps = np.asarray(cell["_trim"], dtype=float)

    if est_method == CS_EST_METHOD_VALUES[2]:
        # reg_did_panel: no trimming, w.treat = w.cont = i.weights * D
        w_treat = iw * D
        w_cont = iw * D
        reg_att_treat = w_treat * dY
        reg_att_cont = w_cont * out_delta
        eta_treat = np.mean(reg_att_treat) / np.mean(w_treat)
        eta_cont = np.mean(reg_att_cont) / np.mean(w_cont)

        weights_ols = iw * (1.0 - D)
        wols_x = (weights_ols[:, None]) * X
        wols_eX = (weights_ols * (dY - out_delta))[:, None] * X
        XpX = wols_x.T @ X / n
        XpX_inv = np.linalg.solve(XpX, np.eye(XpX.shape[0]))
        asy_lin_rep_ols = wols_eX @ XpX_inv

        inf_treat = (reg_att_treat - w_treat * eta_treat) / np.mean(w_treat)
        inf_cont_1 = reg_att_cont - w_cont * eta_cont
        M1 = (w_cont[None, :] @ X).ravel() / n
        inf_cont_2 = asy_lin_rep_ols @ M1
        inf_control = (inf_cont_1 + inf_cont_2) / np.mean(w_cont)
        return inf_treat - inf_control

    # Shared PS-correction machinery for ipw and dr.
    W = ps * (1.0 - ps) * iw
    w_treat = trim_ps * iw * D
    w_cont = trim_ps * iw * ps * (1.0 - D) / (1.0 - ps)
    mw_treat = np.mean(w_treat)
    mw_cont = np.mean(w_cont)

    score_ps = (iw * (D - ps))[:, None] * X
    XtWX_ps = X.T @ (W[:, None] * X)
    Hessian_ps = np.linalg.solve(XtWX_ps, np.eye(XtWX_ps.shape[0])) * n
    asy_lin_rep_ps = score_ps @ Hessian_ps

    if est_method == CS_EST_METHOD_VALUES[1]:
        att_treat = w_treat * dY
        att_cont = w_cont * dY
        eta_treat = np.mean(att_treat) / mw_treat
        eta_cont = np.mean(att_cont) / mw_cont

        inf_treat = (att_treat - w_treat * eta_treat) / mw_treat
        inf_cont_1 = att_cont - w_cont * eta_cont
        M2 = ((w_cont * (dY - eta_cont))[None, :] @ X).ravel() / n
        inf_cont_2 = asy_lin_rep_ps @ M2
        inf_control = (inf_cont_1 + inf_cont_2) / mw_cont
        return inf_treat - inf_control

    if est_method == CS_EST_METHOD_VALUES[0]:
        dr_att_treat = w_treat * (dY - out_delta)
        dr_att_cont = w_cont * (dY - out_delta)
        eta_treat = np.mean(dr_att_treat) / mw_treat
        eta_cont = np.mean(dr_att_cont) / mw_cont

        weights_ols = iw * (1.0 - D)
        wols_x = (weights_ols[:, None]) * X
        wols_eX = (weights_ols * (dY - out_delta))[:, None] * X
        XpX = wols_x.T @ X / n
        XpX_inv = np.linalg.solve(XpX, np.eye(XpX.shape[0]))
        asy_lin_rep_wols = wols_eX @ XpX_inv

        inf_treat_1 = dr_att_treat - w_treat * eta_treat
        M1 = (w_treat[None, :] @ X).ravel() / n
        inf_treat_2 = asy_lin_rep_wols @ M1
        inf_cont_1 = dr_att_cont - w_cont * eta_cont
        M2 = ((w_cont * (dY - out_delta - eta_cont))[None, :] @ X).ravel() / n
        inf_cont_2 = asy_lin_rep_ps @ M2
        M3 = (w_cont[None, :] @ X).ravel() / n
        inf_cont_3 = asy_lin_rep_wols @ M3

        inf_treat = (inf_treat_1 - inf_treat_2) / mw_treat
        inf_control = (inf_cont_1 + inf_cont_2 - inf_cont_3) / mw_cont
        return inf_treat - inf_control

    raise CSSpecError(f"CS_BAD_EST_METHOD: '{est_method}'")


def _exact_periods(series, periods):
    """Whether float cell keys retain the exact membership of sorted periods."""
    if not periods or series.dtype not in (np.dtype(np.int64), np.dtype(np.float64)):
        return False
    if series.dtype.kind == "i":
        return -(2**53) <= periods[0] and periods[-1] <= 2**53
    return np.isfinite(periods[0]) and np.isfinite(periods[-1]) and not series.hasnans


def period_positions(series, periods):
    """Stable source positions for exact, nonmissing period keys."""
    if not _exact_periods(series, periods):
        return None
    codes = pd.Index(periods).get_indexer(series)
    positions, offsets = group_slices(codes, len(periods))
    return {value: positions[offsets[i]:offsets[i + 1]] for i, value in enumerate(periods)}


def att_gt_cell(*, frame, entity, time, y, g, t, base_t, control_group,
                anticipation, covariates, est_method, _cohort=None, _periods=None):
    """Sant'Anna-Zhao panel ATT for one (g,t) cell on sub-sample S(g,t).
    frame must carry the canonical `_did_cohort` column (float, NaN/inf = never-treated).
    Returns att + cell counts + the intermediates the influence-function task needs.

    Intermediate contract (present only on the success return; see that return):
      - All seven arrays (`_units`, `_D`, `_dY`, `_X`, `_ps`, `_mhat`, `_trim`) are
        ROW-ALIGNED on `_units` order — index i refers to the same unit across every array.
      - `_units` (n,): entity ids of the cell complete-case sub-sample S(g,t).
      - `_D` (n,): cohort-g treatment indicator, float 1.0 (treated) / 0.0 (comparison).
      - `_dY` (n,): the long difference Y_t − Y_base_t.
      - `_X` (n, 1+len(covariates)): design matrix WITH a leading intercept column
        (shape (n, 1) when covariates is empty).
      - `_ps` (n,): propensity score, ALREADY clipped to [1e-6, 1-1e-6].
      - `_mhat` (n,): fitted outcome-regression prediction of `_dY`.
      - `_trim` (n,): DRDID `trim.ps` 0/1 weight (the single trim source of truth) —
        control kept iff ps < CS_PS_TRIM, treated always kept. cell_influence_function
        consumes this verbatim so att and IF share one effective sample.
      - Callers MUST check `valid` is True before touching any `_*` intermediate: the
        invalid early returns (empty cell, fully-trimmed side) set valid=False and
        OMIT all seven arrays.
    """
    cohort = frame.groupby(entity)["_did_cohort"].first() if _cohort is None else _cohort
    treated = cohort == g
    comp = comparison_mask(cohort, g=g, t=t, base_t=base_t,
                           control_group=control_group, anticipation=anticipation)
    keep = cohort.index[treated | comp]
    if _periods is None:
        sub = frame.loc[frame[entity].isin(keep) & frame[time].isin([t, base_t]), [entity, time, y]]
    else:
        positions = np.sort(np.concatenate((_periods[t], _periods[base_t])))
        subset = frame.iloc[positions]
        sub = subset.loc[subset[entity].isin(keep), [entity, time, y]]
    from ..econometrics.fit_support import within_values

    values = sub[y]
    stable, _ = within_values(values, sub[entity])
    if stable is not values:
        sub = sub.assign(**{y: stable})
    wide = sub.pivot_table(index=entity, columns=time, values=y)
    # v1.5.6 hardening — Fix #3: if neither required period survived the
    # complete-case pivot (e.g. an all-NaN outcome empties the cell), the
    # `wide[[t, base_t]]` index below raises a bare KeyError that would escape to
    # WORKFLOW_FAILED. Return the invalid-cell shape so estimate_att_gt omits the
    # cell (and raises the structured CS_NO_VALID_CELLS if EVERY cell is invalid).
    if t not in wide.columns or base_t not in wide.columns:
        return {"att": float("nan"), "n_treated": 0, "n_control": 0,
                "valid": False, "warning": "CS_EMPTY_CELL"}
    ok = wide[[t, base_t]].notna().all(axis=1)        # cell-level complete-case
    units = wide.index[ok].to_numpy()
    end, start = wide.loc[units, t], wide.loc[units, base_t]
    dY = (end - start).to_numpy()
    D = treated.reindex(units, fill_value=False).to_numpy(dtype=float)
    if D.sum() == 0 or (1.0 - D).sum() == 0:
        return {"att": float("nan"), "n_treated": int(D.sum()),
                "n_control": int((1 - D).sum()), "valid": False, "warning": "CS_EMPTY_CELL"}
    # covariates at the base period (pre-treatment, time-invariant in this design)
    X = np.ones((len(units), 1))
    if covariates:
        base = frame[frame[time] == base_t] if _periods is None else frame.iloc[_periods[base_t]]
        base_rows = base.drop_duplicates(entity).set_index(entity).loc[units, covariates].to_numpy(float)
        # v1.5.6 hardening round 2 — Fix #1: the cell complete-case must require the
        # base-period COVARIATE values be observed too (spec §3.9). A non-finite
        # covariate row otherwise reaches `sm.Logit(D, X)` and raises a statsmodels
        # MissingDataError (NOT a ValueError) that escapes to WORKFLOW_FAILED. Drop
        # such units and re-filter units/D/dY consistently; if the surviving set has
        # no treated or no control, return the invalid-cell shape so the cell is
        # omitted (→ CS_NO_VALID_CELLS if every cell goes invalid). NO-OP when all
        # covariate rows are finite (the panel.csv oracle).
        cov_ok = np.isfinite(base_rows).all(axis=1)
        if not cov_ok.all():
            units = units[cov_ok]
            dY = dY[cov_ok]
            D = D[cov_ok]
            base_rows = base_rows[cov_ok]
            if D.sum() == 0 or (1.0 - D).sum() == 0:
                return {"att": float("nan"), "n_treated": int(D.sum()),
                        "n_control": int((1 - D).sum()), "valid": False,
                        "warning": "CS_EMPTY_CELL"}
        X = np.column_stack([np.ones(len(units)), base_rows])
    # propensity score: constant => p = treated share (=> weights collapse to 2x2)
    if X.shape[1] == 1:
        ps = np.full(len(units), D.mean())
    else:
        ps = sm.Logit(D, X).fit(disp=0).predict(X)
    ps = np.clip(ps, 1e-6, 1 - 1e-6)
    # DRDID `trim.ps` (0/1 weight, NOT row deletion): treated kept iff ps < 1.01
    # (always), controls kept iff ps < CS_PS_TRIM (0.995). SINGLE SOURCE OF TRUTH —
    # computed once here, stored as `_trim`, and consumed verbatim by
    # `cell_influence_function`, so the point estimate and the influence function
    # (hence SE/bands) can never describe different effective samples.
    trim = np.where(D == 0, ps < CS_PS_TRIM, ps < 1.01).astype(float)
    # Degrade (do NOT raise) if trimming empties either side: with no surviving
    # controls (or treated) the renormalizers raw0.mean()/raw1.mean() are 0, which
    # would silently yield att=nan with valid:True. Return the invalid-cell shape so
    # estimate_att_gt drops just this pathological cell (invariant #5 / v1.5.5.1
    # degrade convention). The empty-cell guard above does NOT catch this case
    # (controls/treated rows exist, they are merely all trimmed).
    if (trim * (1.0 - D)).sum() == 0 or (trim * D).sum() == 0:
        return {"att": float("nan"), "n_treated": int(D.sum()),
                "n_control": int((1 - D).sum()), "valid": False,
                "warning": "CS_FULLY_TRIMMED_CONTROL"}
    # outcome regression on the comparison units (constant if no covariates)
    if X.shape[1] == 1:
        mhat = np.full(len(units), dY[D == 0].mean())
    else:
        ols = sm.OLS(dY[D == 0], X[D == 0]).fit()
        mhat = X @ ols.params
    # Trim is applied as a 0/1 weight on BOTH the treated and control weights, then
    # each side is renormalized by its own (trimmed) mean — matching DRDID's
    # eta.treat = mean(w.treat*·)/mean(w.treat), eta.cont = mean(w.cont*·)/mean(w.cont).
    raw1 = trim * D
    w1 = raw1 / raw1.mean()
    raw0 = trim * ps * (1 - D) / (1 - ps)
    w0 = raw0 / raw0.mean()
    if est_method == CS_EST_METHOD_VALUES[0]:
        att = float(np.mean((w1 - w0) * (dY - mhat)))
    elif est_method == CS_EST_METHOD_VALUES[1]:
        att = float(np.mean((w1 - w0) * dY))
    elif est_method == CS_EST_METHOD_VALUES[2]:
        att = float(np.mean(w1 * (dY - mhat)))
    else:
        raise CSSpecError(f"CS_BAD_EST_METHOD: '{est_method}'")
    # Success return: the `_*` arrays are row-aligned on `_units` (see docstring
    # contract). `_X` carries the leading intercept; `_ps` is already clipped;
    # `_trim` is the DRDID 0/1 trim weight (the trim source of truth).
    return {"att": att, "n_treated": int(D.sum()), "n_control": int((1 - D).sum()),
            "valid": True, "warning": None, "_units": units, "_D": D, "_dY": dY,
            "_X": X, "_ps": ps, "_mhat": mhat, "_trim": trim,
            "_levels": (start, end)}


CS_MAX_GK = 50_000_000   # G*K guard threshold


def entity_positions(index, units):
    """Resolve a complete subset, refusing to scatter unmatched rows into the last slot."""
    if index.hasnans:
        positions = {key: i for i, key in enumerate(index.to_numpy())}
        return np.fromiter((positions[unit] for unit in units), dtype=np.intp, count=len(units))
    indices = index.get_indexer(units)
    if (indices < 0).any():
        raise KeyError(units[indices < 0])
    return indices


def entity_cohorts(frame, entity):
    """Return group-first cohorts plus reusable positions for constant nonmissing-key groups."""
    cohort = frame["_did_cohort"]
    profile = group_variation(frame[entity], cohort, sort=True)
    if profile is not None and not profile[3].any():
        levels, first, _, _ = profile
        return cohort.iloc[first].set_axis(levels.rename(entity)), first
    return frame.groupby(entity)["_did_cohort"].first(), None


def entity_clusters(frame, entity, column, units, error_type, prefix, first=None):
    """Resolve the first observed cluster label for each requested entity in IF order."""
    if not column or column == entity:
        return np.asarray(units)
    if column not in frame.columns:
        raise error_type(f"{prefix}_CLUSTER_COL_MISSING: '{column}' is not a column.")
    try:
        if first is None:
            first = np.flatnonzero(~frame[entity].duplicated())
        by_unit = frame[column].iloc[first].set_axis(pd.Index(frame[entity].iloc[first]))
        labels = by_unit.loc[units]
    except (KeyError, TypeError) as exc:
        raise error_type(f"{prefix}_CLUSTER_COL_BAD: could not resolve cluster column '{column}': {exc}") from exc
    if labels.isna().any():
        raise error_type(f"{prefix}_CLUSTER_COL_NAN: cluster column has missing values.")
    labels = labels.to_numpy().astype(str)
    if not len(labels) or np.all(labels == labels[0]):
        raise error_type(f"{prefix}_CLUSTER_SINGLE: need >= 2 clusters for cluster-robust SE.")
    return labels


def cohort_rows(cohort, units, *, float_keys=False):
    """Return IF-aligned cohort rows and sorted counts excluding never-treated entities."""
    values = cohort.to_numpy()
    if values.dtype == np.float64:
        rows, counts = finite_labels(values, replacement=0.0)
        if not cohort.index.equals(pd.Index(units)):
            rows = rows[entity_positions(cohort.index, units)]
        return rows, {float(g): n for g, n in counts.items()} if float_keys else counts
    rows = np.array([float(cohort.loc[u]) if np.isfinite(cohort.loc[u]) else 0.0 for u in units])
    labels = sorted({float(g) if float_keys else g for g in values if np.isfinite(g)})
    return rows, {g: int((cohort == g).sum()) for g in labels}


def _exact_contrast(cell, method):
    treatment, changes = cell["_D"], cell["_dY"]
    adjusted = method != CS_EST_METHOD_VALUES[1]
    residuals = changes - cell["_mhat"] if adjusted else changes
    levels = [side.reindex(cell["_units"]).to_numpy(float) for side in cell["_levels"]]
    scale = np.maximum(np.abs(levels[0]), np.abs(levels[1]))
    error = np.finfo(float).eps * (scale + np.abs(changes) * (2 + cell["_X"].shape[1]))
    for arm in (0, 1):
        use = treatment == arm
        if np.max((residuals - error)[use]) > np.min((residuals + error)[use]):
            return None
    return float(np.mean(error))


def estimate_att_gt(norm, *, control_group, est_method, base_period,
                    anticipation, covariates, cluster_var) -> EffectEstimateBundle:
    """Assemble per-(g,t) ATT + influence functions into an EffectEstimateBundle.
    Enumerates every (g,t) cell, scatters each cell's observation-level IF into a
    full (G x K) entity-row matrix (zero outside the cell sub-sample), records
    self-describing cell_metadata + the applied sample_spec."""
    frame, entity, time, y = norm.frame, norm.entity, norm.time, norm.y
    cohort, first = entity_cohorts(frame, entity)
    units_all = np.sort(cohort.index.to_numpy())                 # stable row order

    # Resolve per-entity cluster id (entity-default when cluster_var is falsy).
    # Single row convention: clustering lives ONLY here (aux["row_cluster"]); the
    # influence function stays entity-level everywhere downstream.
    # Coerce to string ids so mixed/object dtype can't raise a bare TypeError in the
    # downstream np.unique/sort (escapes the stage's ValueError handler otherwise).
    # The cluster PARTITION is unchanged; only the id labels become strings.
    # cluster_var falsy OR cluster_var == entity -> default entity clustering (identity)
    row_cluster = entity_clusters(frame, entity, cluster_var, units_all, CSSpecError, "CS", first)
    del first
    row_cohort, n_by_g = cohort_rows(cohort, units_all)
    cohorts = list(n_by_g)
    periods = sorted(pd.to_numeric(frame[time]).unique())

    # enumerate cells (g,t): all treated cohorts x all periods with a valid base != t
    cells = []
    period_keys = set(periods) if _exact_periods(frame[time], periods) else periods
    for g in cohorts:
        for t in periods:
            base_t = base_period_for(g=g, t=t, base_period=base_period, anticipation=anticipation)
            if base_t == t or base_t not in period_keys:
                continue
            cells.append((g, float(t), float(base_t)))
    del period_keys
    K = len(cells)
    G = len(units_all)
    if G * max(K, 1) > CS_MAX_GK:
        raise CSSpecError(f"CS_PROBLEM_TOO_LARGE: G*K={G*K} exceeds {CS_MAX_GK}; "
                          "out-of-core IF is deferred (see spec).")

    indexed = period_positions(frame[time], periods) if K > 1 else None
    if indexed is not None:
        columns = list(dict.fromkeys((entity, time, y, *(covariates or ()))))
        if frame.columns.is_unique and all(name in frame for name in columns):
            frame = borrow_design_columns(frame, columns)
    pos = pd.Index(units_all)
    estimates = np.full(K, np.nan)
    obs_if = np.zeros((G, K))                 # observation/unit-level IF (cluster=entity default)
    meta = []
    from ..contracts.model.result_versions import fit_policy

    ps_mins, ps_maxs, omitted = [], [], []
    for k, (g, t, base_t) in enumerate(cells):
        cell = att_gt_cell(frame=frame, entity=entity, time=time, y=y, g=g, t=t,
                           base_t=base_t, control_group=control_group,
                           anticipation=anticipation, covariates=covariates,
                           est_method=est_method, _cohort=cohort, _periods=indexed)
        rec = {"g": g, "t": t, "event_time": t - g, "estimand_type": "att_gt",
               "control_group_rule": control_group,
               "reference_period": reference_period(g=g, anticipation=anticipation),
               "n_treated": cell["n_treated"], "n_control": cell["n_control"],
               "valid": cell["valid"], "warning": cell.get("warning")}
        if cell["valid"]:
            estimates[k] = cell["att"]
            error = _exact_contrast(cell, est_method) if fit_policy() >= 6 else None
            if error is not None:
                rec["exact_contrast"] = True
                rec["contrast_error"] = error
            else:
                inf = cell_influence_function(cell, est_method=est_method)
            # DRDID's cell influence function is defined over the cell SUBSAMPLE of
            # n_cell units (its SE = sqrt(sum(psi^2))/n_cell). did::att_gt embeds it
            # into the full N-unit sample as a full-sample influence function, scaled
            # by N/n_cell, so that sqrt(sum(inf_N^2))/N reproduces the same cell SE
            # and the columns compose correctly under aggregation (matches R's
            # m$inffunc to ~1e-8). Scaling preserves the mean-zero property.
            n_cell = cell["n_treated"] + cell["n_control"]
            scale = G / n_cell
            if error is None:
                obs_if[entity_positions(pos, cell["_units"]), k] = inf * scale
            ps_mins.append(float(np.min(cell["_ps"])))
            ps_maxs.append(float(np.max(cell["_ps"])))
        else:
            omitted.append({"g": g, "t": t, "warning": cell.get("warning")})
        meta.append(rec)

    if not any(m["valid"] for m in meta):
        raise CSSpecError("CS_NO_VALID_CELLS: no (g,t) cell had both a treated and a "
                          "clean comparison group; cannot estimate.")

    # Single row convention: influence_func stays ENTITY-level (N, K). Clustering
    # is applied only at the variance steps (cs_aggregate._se, cs_inference) via
    # aux["row_cluster"]. cluster_ids is descriptive only.
    cif = obs_if
    cluster_ids = np.unique(row_cluster)

    total_treated = sum(n_by_g.values())
    weights = {"n_g": n_by_g,
               "p_g": {g: n_by_g[g] / total_treated for g in cohorts} if total_treated else {}}
    sample_spec = {"control_group": control_group, "est_method": est_method,
                   "base_period": base_period, "anticipation": anticipation,
                   "covariates": list(covariates), "cluster_var": cluster_var}
    # cluster_level is a DESCRIPTIVE tag, not a column name: the literal "entity"
    # when unclustered, or the cluster column name when clustered. So cluster_var and
    # cluster_level may hold the same string (the column) under clustering — Task 9
    # (inference) should key off cluster_var for the actual grouping.
    # Effective clustering: cluster_var == entity is the entity-identity (default),
    # NOT a real cluster column, so it must report cluster_level="entity".
    clustered = bool(cluster_var and cluster_var != entity)
    vcov_config = {"cluster_var": cluster_var if clustered else entity,
                   "cluster_level": cluster_var if clustered else "entity",
                   "confidence_level": 0.95, "band_type": None}   # band_type set by inference
    diagnostics = {"overlap": {"ps_min": min(ps_mins) if ps_mins else None,
                               "ps_max": max(ps_maxs) if ps_maxs else None},
                   "omitted_cells": omitted, "sample_spec": sample_spec}
    # Entity-aligned cohort vector (0 = never-treated) for the aggregation `wif`,
    # plus the cluster assignment of each entity row and the sampling-unit count N.
    aux = {"n_total": int(G), "row_cohort": row_cohort, "row_cluster": row_cluster}
    return EffectEstimateBundle(estimates=estimates, influence_func=cif, aux=aux,
        cluster_ids=cluster_ids, cell_metadata=meta, weights=weights,
        vcov_config=vcov_config, diagnostics=diagnostics)
