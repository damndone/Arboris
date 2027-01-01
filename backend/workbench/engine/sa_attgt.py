"""Sun & Abraham (2021) interaction-weighted estimator — saturated within-OLS stage.

Version 1 reproduces the historical treated-only fit. Version 2 includes
never-treated controls in both fixed effects and cluster scores, with no
treatment interaction for them. Units already treated at entry are excluded.

  1. Two-way FE absorption (alternating id/year demean to convergence) of y and
     every interaction column. Both FEs absorbed — required to reproduce fixest's
     exact collinearity detection.
  2. Interaction columns in fixest natural order = period-primary: iterate e
     ascending (excluding e=-1), then g ascending; include only if >=1 obs.
  3. Sequential collinearity removal (modified Gram-Schmidt, NATURAL order, no
     pivoting): drop column j iff (||v_orth|| / ||v_0||)^2 <= 1e-10.
  4. Solve lstsq(Dkept_absorbed, y_absorbed) -> CATT(g,e).
  5. Version 2 reports a cell only when the panel identifies it (``identified_cells``).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.sparse import coo_array
from scipy.sparse.csgraph import connected_components

from ..contracts.model.result_versions import fit_policy
from ..native_kernels import center_two_way, grouped_sums
from .cs_attgt import EffectEstimateBundle, cohort_rows, entity_clusters, entity_cohorts, entity_positions
from .sa_spec import SASpecError, sa_sample, select_reference_cohort, validate_sa_input

# fixest collin.tol default — relative squared shrinkage below which a column is
# declared exactly collinear with the already-kept basis.
_COLLIN_TOL = 1e-10
# two-way absorption convergence threshold (max abs change of the demeaned vector).
_ABSORB_TOL = 1e-13
_ABSORB_MAX_ITER = 100000


def _absorb_two_way(M, id_codes, yr_codes, n_id, n_yr):
    """Alternating id/year demeaning to convergence. M is (n, k) float64.

    Returns a demeaned copy. Both fixed effects are projected out, which is what
    fixest does internally (and what its collinearity detection assumes)."""
    projected = center_two_way(M, id_codes, yr_codes, n_id, n_yr, tolerance=_ABSORB_TOL, limit=_ABSORB_MAX_ITER)
    if projected is not None:
        centered, converged = projected
        if converged:
            return centered
    else:
        M = np.array(M, dtype=np.float64, copy=True)
        if M.ndim == 1:
            M = M.reshape(-1, 1)
        id_cnt = np.bincount(id_codes, minlength=n_id).astype(np.float64)
        yr_cnt = np.bincount(yr_codes, minlength=n_yr).astype(np.float64)
        sums = np.empty((max(n_id, n_yr), M.shape[1]))
        for _ in range(_ABSORB_MAX_ITER):
            prev = M
            # id-demean
            id_sum = sums[:n_id]
            id_sum.fill(0.)
            np.add.at(id_sum, id_codes, M)
            id_sum /= id_cnt[:, None]
            M = M - id_sum[id_codes]
            # year-demean
            yr_sum = sums[:n_yr]
            yr_sum.fill(0.)
            np.add.at(yr_sum, yr_codes, M)
            yr_sum /= yr_cnt[:, None]
            M -= yr_sum[yr_codes]
            if np.max(np.abs(M - prev)) < _ABSORB_TOL:
                return M
    raise SASpecError(
        f"SA_ABSORB_NO_CONVERGE: two-way FE absorption failed to converge in "
        f"{_ABSORB_MAX_ITER} iterations."
    )


def identified_cells(units, periods, cells, n_units, n_periods, n_cells):
    """Which cells' effects the panel identifies, and how many effect columns the others make redundant.

    ``cells`` numbers each observation's cell, -1 where it carries no effect: a never-treated unit or the
    reference period. Moving every effect by a_i + b_t and the fixed effects by the opposite leaves the fit
    unchanged when a_i = -b_t at each observation without an effect and units of one cell move alike. So an effect
    is fixed exactly when its units and its period are joined through such observations. No tolerance is involved.
    Each separate block of units and periods has one such move that changes no effect, so it is not counted.
    """
    reference = cells < 0
    counts = np.bincount(units[reference], minlength=n_units)
    if counts.size and counts.min() > 0:
        hub = counts.argmax()
        if (counts[hub] >= n_periods
                and np.bincount(periods[reference & (units == hub)], minlength=n_periods).all()
                and np.bincount(cells[~reference], minlength=n_cells).all()):
            return np.ones(n_cells, dtype=bool), 0
    size = n_units + n_periods + n_cells

    def joined(partner):
        return connected_components(coo_array((np.ones(len(units)), (units, partner)), shape=(size, size)), directed=False)

    count, group = joined(np.where(reference, n_units + periods, n_units + n_periods + cells))
    blocks = joined(n_units + periods)[0] - n_cells
    period_of = np.zeros(n_cells, dtype=np.intp)
    period_of[cells[~reference]] = periods[~reference]
    return group[n_units + n_periods:] == group[n_units + period_of], count - blocks


def omission_warnings(omitted_cells):
    """One sentence for each cohort and cause, however many effects it covers."""
    periods = {}
    for cell in omitted_cells:
        periods.setdefault((cell["g"], cell["reference_observed"]), []).append(f"{cell['t']:.15g}")
    return [f"The effect of cohort {g:.15g} in period {', '.join(seen)} is not identified: no untreated observations link them."
            if reference else f"No effect of cohort {g:.15g} is identified: it is not observed in its reference period {g - 1:.15g}."
            for (g, reference), seen in periods.items()]


def estimate_sa_saturated(
    df,
    *,
    entity,
    time,
    y,
    cohort,
    method_version=1,
    _return_internals=False,
):
    """Saturated within-OLS CATT(g,e) coefficients (fixest::sunab equivalent).

    Returns a dict with parallel lists "g"/"e"/"beta" (kept cells, sorted by (g,e)),
    plus "dropped_cells", "ref_cohort", "has_never" and the cells without an effect:
    "collinear_cells" in version 1, "omitted_cells" in version 2.
    """
    df, excluded = sa_sample(df, entity, time, cohort, method_version)
    ent_all = df[entity].to_numpy()
    time_all = df[time].to_numpy()
    from ..econometrics.fit_support import offset_consumes_precision, within_values

    values, _ = within_values(df[y], df[entity])
    y_all = values.to_numpy(dtype=np.float64)
    coh_all = df[cohort].to_numpy(dtype=np.float64)

    # Spec validation (bad inputs -> SASpecError).
    validate_sa_input(cohort=coh_all, times=time_all)
    ref_cohort, has_never = select_reference_cohort(coh_all)

    if method_version == 1:
        all_entity_ids = np.unique(ent_all)
    design = np.isfinite(coh_all) if method_version == 1 else slice(None)
    ent_t = ent_all[design]
    time_t = time_all[design]
    y_t = y_all[design]
    coh_t = coh_all[design]
    rel_t = time_t - coh_t
    treated_entity_ids, ent_codes = np.unique(ent_t, return_inverse=True)
    year_vals, yr_codes = np.unique(time_t, return_inverse=True)
    n_id = treated_entity_ids.size
    n_yr = year_vals.size

    # --- Candidate cells: cohorts getting interaction columns. ---
    finite_cohorts = np.unique(coh_t[np.isfinite(coh_t)])
    if ref_cohort is None:
        interact_cohorts = finite_cohorts
    else:
        interact_cohorts = finite_cohorts[finite_cohorts != ref_cohort]

    # Relative periods present (excluding e = -1, the reference period).
    rel_present = np.unique(rel_t[np.isfinite(rel_t)])
    rel_present = rel_present[rel_present != -1]

    # --- 3. Natural order = period-primary: e ascending, then g ascending. ---
    # Build candidate (g,e) list and their column masks; a column enters the design
    # only if it has >=1 observation. Zero-support candidates -> dropped_cells.
    candidate_keys = []
    support = pd.DataFrame({"g": coh_t, "e": rel_t}, copy=False).groupby(["g", "e"], sort=False).indices
    dropped_cells = []
    for e in rel_present:
        for g in interact_cohorts:
            key = (float(g), float(e))
            if key in support:
                candidate_keys.append(key)
            else:
                dropped_cells.append({"g": float(g), "e": float(e)})

    n_cols = len(candidate_keys)
    if n_cols == 0:
        # No interaction columns survive (e.g. a single treated cohort with no
        # never-treated group -> it is the reference and is excluded). Raise a
        # structured SA_* instead of letting the empty design hit an opaque numpy
        # reduction error inside _absorb_two_way.
        raise SASpecError("SA_NO_IDENTIFIED_CELLS: no identified cohort×event-time "
                          "cell to estimate (need >=2 cohorts, or a never-treated group).")

    # dense indicator columns (one per candidate (g,e); sparse deferred per spec §2.2)
    D = np.zeros((ent_t.size, n_cols), dtype=np.float64)
    cell_codes = np.full(ent_t.size, -1, dtype=np.intp)
    for j, key in enumerate(candidate_keys):
        D[support[key], j] = 1.0
        cell_codes[support[key]] = j
    del support

    # --- 2. Two-way FE absorption of y and all interaction columns. ---
    shift = 0
    if fit_policy() >= 6:
        peak = np.max(np.abs(y_t))
        anchors = np.empty(n_id)
        anchors[ent_codes] = y_t
        changes = y_t - anchors[ent_codes]
        span = np.max(np.abs(changes))
        if offset_consumes_precision(peak, span):
            y_t, peak = changes, span
        del changes, anchors
        shift = int(np.frexp(peak)[1]) - 7 if peak else 0
        if shift:
            y_t = np.ldexp(y_t, -shift)
    y_abs = _absorb_two_way(y_t, ent_codes, yr_codes, n_id, n_yr).ravel()
    if shift:
        y_abs = np.ldexp(y_abs, shift)
    D_abs = _absorb_two_way(D, ent_codes, yr_codes, n_id, n_yr)

    # --- 4. Sequential collinearity removal (modified Gram-Schmidt, natural order). ---
    Q = np.zeros((ent_t.size, 0))  # orthonormal basis of kept columns
    kept_idx = []
    collinear_cells = []
    absorbed = np.zeros(n_cols) if method_version == 1 else np.sqrt(_COLLIN_TOL * np.bincount(cell_codes[cell_codes >= 0]))
    for j in range(n_cols):
        v = D_abs[:, j].copy()
        n0 = np.linalg.norm(v)
        if n0 <= absorbed[j]:
            collinear_cells.append({"g": candidate_keys[j][0], "e": candidate_keys[j][1]})
            continue
        if Q.shape[1] > 0:
            v = v - Q @ (Q.T @ v)
        nv = np.linalg.norm(v)
        if (nv / n0) ** 2 <= _COLLIN_TOL:
            collinear_cells.append({"g": candidate_keys[j][0], "e": candidate_keys[j][1]})
        else:
            Q = np.column_stack([Q, v / nv])
            kept_idx.append(j)

    kept_keys = [candidate_keys[j] for j in kept_idx]
    # solve on the original (non-orthonormalized) kept columns so betas are in the
    # cell basis, not the GS basis
    Dk = D_abs[:, kept_idx] if kept_idx else np.zeros((ent_t.size, 0))

    # --- 5. Solve on kept columns. ---
    if Dk.shape[1] > 0:
        beta_kept, *_ = np.linalg.lstsq(Dk, y_abs, rcond=None)
    else:
        beta_kept = np.zeros(0)

    # --- Return cells sorted by (g, e). ---
    order = sorted(range(len(kept_keys)), key=lambda i: (kept_keys[i][0], kept_keys[i][1]))
    if method_version == 2:
        identified, free = identified_cells(ent_codes, yr_codes, cell_codes, n_id, n_yr, n_cols)
        if free != len(collinear_cells):
            raise SASpecError("SA_RANK_UNCERTAIN: the panel is too weakly connected to separate its effects in double "
                              "precision. Drop units or periods with few comparisons, or use cs_did.")
        order = [i for i in order if identified[kept_idx[i]]]
        referenced = set(coh_t[rel_t == -1].tolist())
        omitted_cells = [{"g": g, "t": g + e, "reference_observed": g in referenced}
                         for j, (g, e) in sorted(enumerate(candidate_keys), key=lambda item: item[1]) if not identified[j]]
        if not order:
            raise SASpecError("SA_NO_IDENTIFIED_CELLS: no effect can be told apart from the unit and period effects. "
                              f"{omission_warnings(omitted_cells)[0]} "
                              "Number the periods consecutively and keep each cohort's last untreated period.")
    g_out = [kept_keys[i][0] for i in order]
    e_out = [kept_keys[i][1] for i in order]
    beta_out = [float(beta_kept[i]) for i in order]

    res = {
        "g": g_out,
        "e": e_out,
        "beta": beta_out,
        **({"collinear_cells": collinear_cells} if method_version == 1 else {"omitted_cells": omitted_cells}),
        "dropped_cells": dropped_cells,
        "ref_cohort": ref_cohort,
        "has_never": has_never,
    }

    if fit_policy() >= 6 and Dk.shape[1]:
        fitted = Dk @ beta_kept
        size = max(np.max(np.abs(y_abs)), np.max(np.abs(fitted)))
        error = np.finfo(float).eps * (peak + size * max(Dk.shape))
        if np.max(np.abs(y_abs - fitted)) <= error:
            res["exact_fit"] = True
    if method_version == 2:
        res.update(always_treated_excluded=excluded, design_rows=len(df))
    if _return_internals:
        if method_version == 2:
            all_entity_ids = treated_entity_ids
        res["_internals"] = {
            "Dk": Dk,
            "y_abs": y_abs,
            "beta_kept": np.asarray(beta_kept, dtype=np.float64),
            "kept_keys": list(kept_keys),
            "ent_codes": ent_codes,
            "treated_entity_ids": treated_entity_ids,
            "all_entity_ids": all_entity_ids,
            "N_all": int(all_entity_ids.size),
        }

        if method_version == 2:
            res["_internals"]["sample"] = df
            pairs = int(n_id) * int(n_yr)
            res["_internals"]["balanced"] = bool(
                pairs <= ent_codes.size and np.bincount(ent_codes * n_yr + yr_codes, minlength=pairs).all()
            )
    return res


def sa_influence(res) -> np.ndarray:
    """N_all-scaled analytic entity influence function for the SA CATT(g,e).

    Returns an (N_all, K) matrix aligned to res["g"]/res["e"] (sorted-(g,e) order),
    one row per entity in np.unique(all entities) order, never-treated rows = 0 in version 1 only.

    This is the v1.5.8 linchpin: the N_all scale factor makes
    cs_aggregate._se(IF[:, k], row_cluster, N_all) reproduce fixest's BARE
    (ssc adj=FALSE,cluster.adj=FALSE) cluster vcov, and (IF_k·IF_l)/N_all^2 the
    full vcov off-diagonals — so the shared cs_aggregate SE path and the
    honest-DID adapter work for SA for free.

    Recipe (validated to <=5e-13 vs the committed fixest oracle):
        phi_i = N_all * (Dk'Dk)^+ @ (sum_t Dk_it * eps_it),  eps = within residuals
    accumulated over each entity in the design. Columns are reordered from kept_keys (solve order) to the
    sorted res["g"]/res["e"] return order.
    """
    I = res["_internals"]
    Dk = I["Dk"]
    beta = np.asarray(I["beta_kept"], dtype=np.float64)
    ent_codes = I["ent_codes"]
    N_all = int(I["N_all"])

    if res.get("exact_fit"):
        return np.zeros((N_all, len(res["beta"])))
    resid = I["y_abs"] - Dk @ beta                  # within residuals eps_hat
    XtX_inv = np.linalg.pinv(Dk.T @ Dk)             # identified-subspace bread (K x K)
    n_tre = len(I["treated_entity_ids"])
    ent_sum = grouped_sums(Dk, ent_codes, n_tre, weights=resid)  # sum_t per treated entity
    phi_treated = N_all * (ent_sum @ XtX_inv.T)     # (n_treated, K), N_all-scaled

    # scatter into (N_all, K): never-treated rows stay 0
    rows = (slice(None) if I["all_entity_ids"] is I["treated_entity_ids"]
            else entity_positions(pd.Index(I["all_entity_ids"]), I["treated_entity_ids"]))

    # reorder columns from kept_keys (solve order) to sorted res["g"]/res["e"]
    key_to_col = {k: c for c, k in enumerate(I["kept_keys"])}
    out_cols = [key_to_col[(float(g), float(e))] for g, e in zip(res["g"], res["e"])]
    phi_full = np.zeros((N_all, len(out_cols)), order="F")
    for position, column in enumerate(out_cols):
        phi_full[rows, position] = phi_treated[:, column]
    return phi_full


def estimate_sa(norm, *, cluster_var=None, method_version=1) -> EffectEstimateBundle:
    """Wrap the SA CATT(g,e) estimator + influence function into the shared
    EffectEstimateBundle contract (the estimator-agnostic seam that Callaway-
    Sant'Anna also emits), so cs_aggregate / honest-DID consume SA for free.

    Mirrors `estimate_att_gt` (cs_attgt.py) row construction exactly: entity rows
    in `units_all = np.sort(unique entity ids)` order (== the order sa_influence
    places IF rows in), per-entity cluster ids (entity-default), an entity-aligned
    cohort vector (0 = never-treated), cohort sizes, valid-only self-describing
    cell_metadata, and the applied sample_spec. Only identified (g,e) cells enter;
    the estimator has already valid-filtered (zero-support -> dropped, collinear
    -> removed), so every emitted cell is `valid: True`.
    """
    frame, entity, time, y = norm.frame, norm.entity, norm.time, norm.y
    res = estimate_sa_saturated(frame, entity=entity, time=time, y=y,
                                cohort="_did_cohort", method_version=method_version, _return_internals=True)
    frame = res["_internals"].get("sample", frame)
    IF = sa_influence(res)                                   # (N_all, K), aligned to res g/e
    estimates = np.asarray(res["beta"], dtype=float)

    cohort, first = entity_cohorts(frame, entity)
    units_all = np.sort(cohort.index.to_numpy())            # IF row order (== np.unique)
    N = res["_internals"]["N_all"]

    # Per-entity cluster id (entity-default when cluster_var is falsy/== entity).
    # Single row convention: clustering lives ONLY here (aux["row_cluster"]); the
    # IF stays entity-level everywhere downstream.
    clustered = bool(cluster_var and cluster_var != entity)
    # Mirror cs_attgt's cluster guards so a degenerate user cluster column never
    # produces a silently-wrong SE (the worst failure for an econometrics tool).
    # Coerce to string ids so mixed/object dtype can't raise a bare TypeError (or
    # yield garbage) in the downstream np.unique/sort; the PARTITION is unchanged.
    row_cluster = entity_clusters(frame, entity, cluster_var, units_all, SASpecError, "SA", first)
    del first

    # Entity-aligned cohort vector (0 = never-treated) for the aggregation `wif`.
    row_cohort, n_by_g = cohort_rows(cohort, units_all, float_keys=True)

    # Cohort entity counts (treated cohorts only).
    total_treated = sum(n_by_g.values())
    weights = {"n_g": n_by_g,
               "p_g": {g: n_by_g[g] / total_treated for g in n_by_g} if total_treated else {}}

    # cell_metadata — only identified cells enter (estimator already valid-filtered).
    meta = [{"g": float(g), "t": float(g + e), "event_time": float(e), "valid": True,
             "n_treated": n_by_g.get(float(g), 0), "n_control": None, "warning": None}
            for g, e in zip(res["g"], res["e"])]

    # Balanced flag (every entity observed at every observed period) — used by Task 8.
    if method_version == 2:
        balanced = res["_internals"]["balanced"]
    else:
        obs_per_entity = frame.groupby(entity)[time].nunique()
        n_periods = frame[time].nunique()
        balanced = bool((obs_per_entity == n_periods).all())

    diagnostics = {"dropped_cells": res["dropped_cells"],
                   **{key: res[key] for key in ("collinear_cells", "omitted_cells") if key in res},
                   "support_zero_cells": res["dropped_cells"],
                   "balanced": balanced,
                   "sample_spec": {"estimator": "sun_abraham", "cluster_var": cluster_var,
                                   "ref_cohort": res["ref_cohort"], "has_never": res["has_never"]}}
    if res.get("exact_fit"):
        diagnostics["exact_fit"] = True
    if method_version == 2:
        diagnostics.update(always_treated_excluded=res["always_treated_excluded"], design_rows=res["design_rows"])
    vcov_config = {"cluster_var": cluster_var if clustered else entity,
                   "cluster_level": cluster_var if clustered else "entity",
                   "confidence_level": 0.95, "band_type": None}
    aux = {"n_total": int(N), "row_cohort": row_cohort, "row_cluster": row_cluster}
    return EffectEstimateBundle(estimates=estimates, influence_func=IF, aux=aux,
        cluster_ids=np.unique(row_cluster), cell_metadata=meta, weights=weights,
        vcov_config=vcov_config, diagnostics=diagnostics)
