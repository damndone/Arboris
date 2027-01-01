from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from ..contracts.model.result_versions import fit_policy
from ..econometrics.runner import run_event_study
from ..econometrics.normalize import reported_probability
from ..econometrics.panel_inference import coefficient_probabilities
from .goodman_bacon import goodman_bacon_decompose, cell_locations
from .did_spec import NormalizedDID


def _att_from_fitted(fitted) -> dict:
    if fitted.params.get("_did_D") is None:
        raise ValueError(
            "DID_ATT_ABSORBED: the treatment indicator _did_D was absorbed/dropped; "
            "ATT not identified"
        )
    est = float(fitted.params["_did_D"])
    se = float(fitted.std_errors["_did_D"])
    tails = {}
    p = float(coefficient_probabilities(fitted, details=tails)["_did_D"])
    ci = fitted.conf_int().loc["_did_D"]
    return {"estimate": est, "std_error": se, "pvalue": reported_probability(p) if np.isfinite(p) else None,
            **tails.get("_did_D", {}),
            "ci": [float(ci.iloc[0]), float(ci.iloc[1])], "spec": "twfe"}


def _comparison(fitted, norm, frame, cluster, controls=None):
    """Check the fit while it is live. Retain neither its data nor its index."""
    from ..econometrics.fit_support import relative_frame

    native = fitted.model
    extras = [term for term in native.exog.vars if term not in {"Intercept", "_did_D"}]
    x = list(controls) if controls is not None else extras
    if extras or x:
        return x, f"Plain 2x2 comparisons omit controls {', '.join(x or extras)}."
    if not native.entity_effects or not native.time_effects or not np.all(native.weights.values2d == 1):
        return x, "Plain 2x2 comparisons require equal weights and both unit and time effects."
    if fitted.nobs != len(frame):
        for column in (norm.y, cluster):
            if column and frame[column].hasnans:
                bad = frame[column].isna()
                cells = cell_locations(frame, norm.entity, norm.time, bad)
                return x, f"The balanced panel is missing {int(bad.sum())} {column} values including {cells}."
        return x, f"The {norm.y} fit retained {fitted.nobs} of {len(frame)} rows."
    index = native.dependent.index
    for level, name in enumerate((norm.entity, norm.time)):
        if not index.get_level_values(level).equals(pd.Index(frame[name])):
            return x, f"The fitted {name} keys differ from the comparison grid."
    outcome = relative_frame(frame, getattr(fitted, "linear_origins", {}))[norm.y]
    if not np.array_equal(outcome.to_numpy(), native.dependent.values2d[:, 0]):
        return x, f"The fitted {norm.y} values differ from the comparison grid."
    treatment = (frame[norm.time] >= frame["_did_cohort"]).fillna(False)
    if not np.array_equal(treatment, native.exog.dataframe["_did_D"]):
        return x, f"The fitted treatment for {norm.time} differs from the adoption grid."
    return x, None


def prepare_did_att(fitted: Any, norm=None, *, cluster=None, controls=None) -> dict[str, Any] | ValueError:
    """Capture the ATT or its diagnostic error without retaining the fit."""
    try:
        att = _att_from_fitted(fitted)
        if norm is not None and fit_policy() >= 6:
            att["_comparison"] = _comparison(fitted, norm, norm.frame, cluster, controls)
        return att
    except Exception as exc:  # noqa: BLE001 - diagnostics publish the error message
        return ValueError(str(exc))


def _parallel_trends(event_study: dict) -> dict:
    """Joint Wald test that every pre-period (lead) coefficient is zero.

    Uses the leads' full covariance, as Stata's ``testparm``: F(q, G - 1) under
    clustered errors, chi2(q) / q against F(q, inf) otherwise. (Before v1.8.11
    this averaged the squared t statistics, which ignores the correlation
    between the leads.)"""
    terms = event_study.get("pre_period_terms") or []
    if not terms:
        return {"test": "joint_pre_leads_f", "statistic": None, "pvalue": None,
                "n_pre_leads": 0, "verdict": "unavailable", "reason": "no_estimable_pre_period_leads",
                "message": "No pre-period leads available to test."}
    beta = np.asarray([np.nan if v is None else v for v in event_study["pre_period_estimates"]], dtype=float)
    covariance = np.asarray(
        [[np.nan if v is None else v for v in row] for row in event_study["pre_period_covariance"]], dtype=float
    )
    # An absorbed lead has no estimate; the test covers the leads that have one.
    keep = np.isfinite(beta) & np.isfinite(np.diag(covariance)) & (np.diag(covariance) > 0)
    beta, covariance = beta[keep], covariance[np.ix_(keep, keep)]
    q = int(keep.sum())
    if q == 0:
        return {"test": "joint_pre_leads_f", "statistic": None, "pvalue": None,
                "n_pre_leads": 0, "verdict": "unavailable", "reason": "no_estimable_pre_period_leads",
                "message": "No estimable pre-period leads available to test."}
    f_stat = float(beta @ np.linalg.solve(covariance, beta) / q)
    df_den = event_study.get("effective_df")
    pvalue = float(stats.f.sf(f_stat, q, df_den)) if df_den else float(stats.chi2.sf(f_stat * q, q))
    df1 = q
    verdict = "rejected" if pvalue < 0.05 else "not_rejected"
    return {"test": "joint_pre_leads_f" if df_den else "joint_pre_leads_wald", "statistic": f_stat if df_den else f_stat*q,
            "pvalue": reported_probability(pvalue), "n_pre_leads": df1, "verdict": verdict,
            "df_num": q, "df_den": df_den,
            "distribution": "F" if df_den else "chi2",
            "statistic_definition": "wald_over_q" if df_den else "wald_chi_square",
            "tested_pre_leads": [term for term, included in zip(terms, keep) if included],
            "omitted_pre_leads": [term for term, included in zip(terms, keep) if not included],
            "message": (
                "Zero pre-period coefficients are not rejected; this does not establish counterfactual parallel trends."
                if verdict == "not_rejected" else
                "Zero pre-period coefficients are rejected; review the design and identifying assumptions.")}


def build_did_diagnostics(fitted: Any, norm: NormalizedDID, frame, *,
                          covariance: str = "clustered", cluster_col: str | None = None,
                          prepared_att: dict[str, Any] | ValueError | None = None) -> dict:
    """Build DID diagnostics using the fitted ATT or its prepared summary."""
    strict = fit_policy() >= 6
    if isinstance(prepared_att, ValueError):
        raise prepared_att
    att = _att_from_fitted(fitted) if prepared_att is None else prepared_att.copy()
    controls, mismatch = [], None
    if strict:
        prepared = att.pop("_comparison", ([], "The fitted comparison could not be verified."))
        if fitted is not None:
            controls, mismatch = _comparison(fitted, norm, frame, cluster_col)
        else:
            controls, mismatch = prepared
    # The event study is unidentified for a single treatment cohort (event-time
    # indicators collinear with the time fixed effects). Skip it gracefully — the
    # ATT is still valid — exactly as Bacon is skipped on an unbalanced panel.
    try:
        # The event study deep-copies its input and retains it during both fits.
        event_columns = {norm.y, norm.entity, norm.time, "_did_event_time", cluster_col}
        event_frame = pd.DataFrame(
            {column: frame[column] for column in frame.columns if column in event_columns},
            index=frame.index, copy=False,
        )
        es = run_event_study(event_frame, y=norm.y, x=[], entity=norm.entity,
                             time=norm.time, event_time_col="_did_event_time",
                             ref_period=-1, covariance=covariance, cluster_col=cluster_col)
        es["applicable"] = True
    except ValueError as exc:
        if not str(exc).startswith(
            ("DID_EVENT_STUDY_UNIDENTIFIED", "DID_EVENT_TIME_NONINTEGER")
        ):
            raise
        es = {"applicable": False, "message": str(exc), "event_time": [],
              "coef": [], "se": [], "ci_lower": [], "ci_upper": [], "ref_period": -1}

    att["covariance"] = covariance
    pt = _parallel_trends(es)
    if controls and es["applicable"]:
        es["excluded_controls"] = controls
        es["message"] = f"Unadjusted event study omits {', '.join(controls)} and uses {es['nobs']} observations."
        pt["message"] = f"This test covers the unadjusted event study only. {pt['message']}"

    # Goodman-Bacon requires a balanced panel; skip gracefully if it can't run.
    try:
        if mismatch:
            raise ValueError(f"DID_BACON_UNSUPPORTED: {mismatch}")
        bacon = goodman_bacon_decompose(frame, y=norm.y, entity=norm.entity,
                                        time=norm.time, cohort="_did_cohort", normalized=strict)
        if strict and not np.isclose(bacon["weighted_avg"], att["estimate"], rtol=1e-12, atol=1e-12):
            raise ValueError("DID_BACON_UNSUPPORTED: the decomposition does not reconstruct the fitted coefficient.")
        bacon["applicable"] = True
    except ValueError as exc:
        # Only the panel-shape contract errors mean "skip Bacon"; any other
        # ValueError is a real bug and must propagate, not be mislabeled.
        if not str(exc).startswith(("DID_UNBALANCED_PANEL", "DID_BACON_EMPTY_CELL", "DID_BACON_UNSUPPORTED")):
            raise
        message = f"{exc} Use the fitted TWFE coefficient directly." if strict else str(exc)
        bacon = {"applicable": False, "message": message,
                 "components": [], "weighted_avg": None, "forbidden_weight": None}

    out = {
        "att": att,
        "event_study": es,
        "parallel_trends": pt,
        "goodman_bacon": bacon,
        "spec": norm.summary,
    }
    if norm.summary.get("staggered"):
        fw = bacon.get("forbidden_weight")
        fw_txt = f" (Goodman-Bacon weight {fw:.0%})" if isinstance(fw, (int, float)) else ""
        out["interpretation_restriction"] = (
            "Staggered adoption detected. The TWFE estimate mixes good and "
            f"'forbidden' comparisons{fw_txt}. For staggered designs prefer a "
            "modern estimator — see Layer 2 (Callaway-Sant'Anna)."
        )
        if strict and not bacon["applicable"]:
            out["interpretation_restriction"] = (
                "Staggered adoption detected. Comparison weights are unavailable. "
                "Review the fitted TWFE specification or consider Layer 2 (Callaway-Sant'Anna)."
            )
    return out
