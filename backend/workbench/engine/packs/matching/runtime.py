"""Explicit, bounded ATT matching and covariate-balance evidence."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
from typing import Any
import warnings

import numpy as np
import pandas as pd
import statsmodels.api as sm
from statsmodels.discrete.discrete_model import Logit

from workbench.contracts.model.matching import MatchingInput, make_matching_result
from workbench.contracts.model.term_names import require_unique_terms
from workbench.engine.packs.p7_common import make_p7_scope
from workbench.data_v2 import all_finite, all_zero_one, ordered_page
from workbench.native_kernels import standardized_norm_bounds


class MatchingPackError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise MatchingPackError(reason_code, message)


def _policy_input(operation_id: str, *, outcome_column: str | None, **kwargs: Any) -> MatchingInput:
    value = {
        "operation_id": operation_id,
        "treatment_column": kwargs["treatment_column"],
        "outcome_column": outcome_column,
        "covariate_columns": list(kwargs["covariate_columns"]),
        "id_column": kwargs["id_column"],
        "estimand": "ATT" if operation_id == "matching.att" else "covariate_balance",
        "propensity_policy": kwargs.get("propensity_policy"),
        "matching_geometry_policy": kwargs.get("matching_geometry_policy"),
        "support_distance_policy": kwargs.get("support_distance_policy"),
        "ratio": kwargs.get("ratio"),
        "caliper": kwargs.get("caliper"),
        "replacement": kwargs.get("replacement"),
        "tie_policy": kwargs.get("tie_policy"),
        "common_support_policy": kwargs.get("common_support_policy"),
        "unmatched_policy": kwargs.get("unmatched_policy"),
        "balance_threshold": kwargs.get("balance_threshold"),
        "missing_policy": kwargs.get("missing_policy"),
    }
    try:
        return MatchingInput.from_dict(value)
    except Exception as exc:
        message = str(exc)
        if "propensity" in message:
            message += (
                '. propensity_policy takes exactly these fields, for example {"model": "logit", "solver": "newton", '
                '"max_iter": 100, "tolerance": 1e-8, "min_probability": 1e-6, "max_probability": 0.999999}'
            )
        _fail("MATCHING_INVALID_POLICY", message)


def _validate_frame(frame: Any, request: MatchingInput, *, require_outcome: bool):
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        _fail("MATCHING_INVALID_INPUT", "frame must be a non-empty DataFrame")
    required = [request.treatment_column, request.id_column, *request.covariate_columns]
    if require_outcome:
        required.append(request.outcome_column or "")
    if any(column not in frame.columns for column in required):
        _fail("MATCHING_MISSING_COLUMN", "a declared matching column is absent")
    if frame[request.id_column].isna().any() or frame[request.id_column].duplicated().any():
        _fail("MATCHING_DUPLICATE_ID", "id_column must be complete and unique")
    treatment = frame[request.treatment_column]
    if pd.api.types.is_bool_dtype(treatment):
        _fail("MATCHING_TREATMENT", "boolean treatment must be explicitly encoded as 0/1")
    try:
        treatment_values = treatment.to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise MatchingPackError("MATCHING_TREATMENT", "treatment must be numeric 0/1") from exc
    if not all_zero_one(treatment_values) or not treatment_values.any() or treatment_values.all():
        _fail("MATCHING_TREATMENT", "treatment must contain both numeric 0 and 1")
    for column in request.covariate_columns:
        series = frame[column]
        if not pd.api.types.is_numeric_dtype(series):
            _fail("MATCHING_NON_NUMERIC", f"covariate {column} must use a numeric dtype")
        try:
            values = series.to_numpy(dtype=float)
        except (TypeError, ValueError) as exc:
            raise MatchingPackError("MATCHING_NON_NUMERIC", f"covariate {column} must be numeric") from exc
        if not all_finite(values):
            _fail("MATCHING_NONFINITE", f"covariate {column} must be finite")
    if require_outcome:
        if not pd.api.types.is_numeric_dtype(frame[request.outcome_column or ""]):
            _fail("MATCHING_NON_NUMERIC", "outcome must use a numeric dtype")
        try:
            outcomes = frame[request.outcome_column or ""].to_numpy(dtype=float)
        except (TypeError, ValueError) as exc:
            raise MatchingPackError("MATCHING_NON_NUMERIC", "outcome must be numeric") from exc
        if not all_finite(outcomes):
            _fail("MATCHING_NONFINITE", "outcome must be finite")
    return treatment_values, np.flatnonzero(treatment_values == 1.0), np.flatnonzero(treatment_values == 0.0)


def _fit_propensity(matrix, treatment, request: MatchingInput) -> tuple[np.ndarray, list[str]]:
    design = sm.add_constant(matrix, has_constant="add")
    names = ["const", *request.covariate_columns]
    require_unique_terms(names, error=lambda message: MatchingPackError("MATCHING_PROPENSITY_FAILURE", message))
    policy = dict(request.propensity_policy)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fitted = Logit(treatment, design).fit(method=policy["solver"], maxiter=policy["max_iter"], tol=policy["tolerance"], disp=0)
    except (ArithmeticError, FloatingPointError, ValueError, np.linalg.LinAlgError) as exc:
        raise MatchingPackError("MATCHING_PROPENSITY_FAILURE", f"propensity model failed: {exc}") from exc
    if not bool(getattr(fitted, "mle_retvals", {}).get("converged", True)):
        _fail("MATCHING_PROPENSITY_FAILURE", "propensity model did not converge")
    probabilities = np.asarray(fitted.predict(design), dtype=float)
    if not all_finite(probabilities):
        _fail("MATCHING_PROPENSITY_EXTREME", "propensity probabilities are non-finite")
    lower, upper = float(policy["min_probability"]), float(policy["max_probability"])
    if np.any(probabilities < lower) or np.any(probabilities > upper):
        outside = int(np.count_nonzero((probabilities < lower) | (probabilities > upper)))
        _fail(
            "MATCHING_PROPENSITY_EXTREME",
            f"{outside} of {probabilities.size} propensity probabilities are outside the declared bounds "
            f"[{lower:g}, {upper:g}]; observed range [{probabilities.min():.3g}, {probabilities.max():.3g}]",
        )
    return probabilities, names


def _logit(value: np.ndarray) -> np.ndarray:
    return np.log(value / (1.0 - value))


def _scope(estimand: str) -> dict[str, Any]:
    return make_p7_scope(
        estimand=estimand,
        input_semantics="binary treatment, numeric outcome/covariates, explicit propensity support, and standardized-covariate matching geometry",
        assumptions=[
            "conditional exchangeability within measured covariates is a substantive assumption",
            "the declared propensity model and common-support rule are adequate",
        ],
        limitations=[
            "unmeasured confounding, measurement error, and propensity misspecification remain possible",
            "matching changes the supported population and does not recover an unsupported ATE automatically",
        ],
        not_claimed=["the matched difference is not an unconditional causal claim", "balance evidence is not proof of exchangeability"],
        unsupported_extensions=["ATE, weighting, full matching, Mahalanobis distance, and automatic method selection"],
    )


def _balance_metrics(treated: np.ndarray, control: np.ndarray):
    pooled = 0.0
    ratio = None
    if treated.size > 1 and control.size > 1:
        left, right = float(np.var(treated, ddof=1)), float(np.var(control, ddof=1))
        pooled = math.sqrt(max((left + right) / 2.0, 0.0))
        if right != 0.0:
            ratio = left / right
    if pooled == 0.0:
        return (0.0 if np.isclose(float(np.mean(treated)), float(np.mean(control))) else None), ratio
    return float((np.mean(treated) - np.mean(control)) / pooled), ratio


def prepare_balance(frame, *, treatment_column, covariate_columns, id_column, matched_pairs=None, balance_threshold=0.1, missing_policy="reject"):
    request = _policy_input(
        "matching.balance", treatment_column=treatment_column, outcome_column=None,
        covariate_columns=covariate_columns, id_column=id_column,
        propensity_policy={"model": "logit", "solver": "newton", "max_iter": 200, "tolerance": 1e-10, "min_probability": 1e-6, "max_probability": 1.0 - 1e-6},
        matching_geometry_policy="standardized_covariate_euclidean_v1",
        support_distance_policy="absolute_logit_difference",
        ratio=1, caliper=None, replacement=False,
        tie_policy="stable_first", common_support_policy="reject_disjoint_no_trim_v1",
        unmatched_policy="reject",
        balance_threshold=balance_threshold, missing_policy=missing_policy,
    )
    _, treated, controls = _validate_frame(frame, request, require_outcome=False)
    matched = None
    if matched_pairs is not None:
        try:
            matched = tuple(np.fromiter((int(pair[key]) for pair in matched_pairs), dtype=np.intp)
                            for key in ("treated_position", "control_position"))
        except (KeyError, TypeError, ValueError) as exc:
            raise MatchingPackError("MATCHING_INVALID_PAIRS", "matched_pairs must contain positions") from exc
    return request, treated, controls, matched


def assess_balance(frame: pd.DataFrame, *, treatment_column: str, covariate_columns: Sequence[str], id_column: str, matched_pairs: Sequence[Mapping[str, Any]] | None = None, balance_threshold: float | None = 0.1, missing_policy: str = "reject") -> dict[str, Any]:
    request, treated, controls, matched = prepare_balance(
        frame, treatment_column=treatment_column, covariate_columns=covariate_columns, id_column=id_column,
        matched_pairs=matched_pairs, balance_threshold=balance_threshold, missing_policy=missing_policy,
    )
    return _balance(frame, request, treated, controls, matched)


def _balance(value, request, treated, controls, matched):
    balance_threshold = request.balance_threshold
    evidence: dict[str, Any] = {}
    for column in request.covariate_columns:
        array = value[column].to_numpy(dtype=float)
        before = _balance_metrics(array[treated], array[controls])
        after = before if matched is None else _balance_metrics(array[matched[0]], array[matched[1]])
        evidence[column] = {
            "before_smd": before[0],
            "after_smd": after[0],
            "before_variance_ratio": before[1],
            "after_variance_ratio": after[1],
        }
    threshold_ok = balance_threshold is None or all(item["after_smd"] is not None and abs(float(item["after_smd"])) <= float(balance_threshold) for item in evidence.values())
    result = {
        "estimand": "covariate_balance",
        "balance_ok": bool(threshold_ok),
        "causal_claim_eligible": bool(threshold_ok and matched is not None),
        "balance_threshold": balance_threshold,
        "covariates": evidence,
        "matched_pair_count": 0 if matched is None else len(matched[0]),
        "scope": _scope("covariate balance before and after declared matches"),
    }
    return make_matching_result(operation_id="matching.balance", status="completed", reason_code="MATCHING_COMPLETED", n_observations=len(value), result=result)


def _nearest_controls(matrix, scales, logits, treated, available, ratio, caliper):
    """Only prune strict lower-bound misses beyond the largest of ratio feasible distances."""
    def distance(control):
        return np.linalg.norm((matrix[treated] - matrix[control]) / scales)

    primary = standardized_norm_bounds(matrix, scales, treated, available) if len(available) > ratio else None
    if primary is None:
        primary = np.fromiter(map(distance, available), dtype=float, count=len(available))
    else:
        seeds = np.array([primary.argmin()]) if ratio == 1 else np.argpartition(primary, ratio - 1)[:ratio]
        for i in seeds:
            primary[i] = distance(available[i])
        pending = primary <= primary[seeds].max()
        pending[seeds] = False
        for i in np.flatnonzero(pending):
            primary[i] = distance(available[i])
    secondary = np.abs(logits[treated] - logits[available])
    if not all_finite(primary) or not all_finite(secondary):
        order = sorted(range(len(available)), key=lambda i: (primary[i], secondary[i], available[i]))
        if caliper is not None:
            order = [i for i in order if primary[i] <= float(caliper)]
        return np.asarray(order[:ratio], dtype=np.intp)
    if len(primary) < ratio:
        return np.flatnonzero(primary <= float(caliper)) if caliper is not None else np.arange(len(primary))
    if ratio == 1:
        cutoff = primary.min()
    else:
        boundary = ordered_page(pd.Series(primary, copy=False), offset=ratio - 1, limit=1, descending=False)[0]
        cutoff = primary[boundary]
    if caliper is not None:
        cutoff = min(cutoff, float(caliper))
    eligible = np.flatnonzero(primary <= cutoff)
    order = np.lexsort((available[eligible], secondary[eligible], primary[eligible]))
    return eligible[order[:ratio]]


def prepare_att(frame, **parameters):
    request = _policy_input("matching.att", **parameters)
    treatment, treated, controls = _validate_frame(frame, request, require_outcome=True)
    return request, treatment, treated, controls


def estimate_att(frame: pd.DataFrame, *, treatment_column: str, outcome_column: str, covariate_columns: Sequence[str], id_column: str, propensity_policy: Mapping[str, Any], matching_geometry_policy: str, support_distance_policy: str, ratio: int, caliper: float | None, replacement: bool, tie_policy: str, common_support_policy: str, unmatched_policy: str, balance_threshold: float | None, missing_policy: str) -> dict[str, Any]:
    request, treatment, treated, controls = prepare_att(
        frame, outcome_column=outcome_column, treatment_column=treatment_column,
        covariate_columns=covariate_columns, id_column=id_column, propensity_policy=propensity_policy,
        matching_geometry_policy=matching_geometry_policy, support_distance_policy=support_distance_policy,
        ratio=ratio, caliper=caliper, replacement=replacement, tie_policy=tie_policy,
        common_support_policy=common_support_policy, unmatched_policy=unmatched_policy,
        balance_threshold=balance_threshold, missing_policy=missing_policy,
    )
    covariate_matrix = frame[list(request.covariate_columns)].copy().to_numpy(dtype=float)
    for column in covariate_matrix.T:
        left, right = column[treated], column[controls]
        if left.max() < right.min() or right.max() < left.min():
            _fail("MATCHING_NO_COMMON_SUPPORT", "a declared covariate has disjoint treated/control ranges")
    probabilities, propensity_names = _fit_propensity(covariate_matrix, treatment, request)
    treated_prob, control_prob = probabilities[treated], probabilities[controls]
    lower, upper = max(float(treated_prob.min()), float(control_prob.min())), min(float(treated_prob.max()), float(control_prob.max()))
    if lower > upper:
        _fail("MATCHING_NO_COMMON_SUPPORT", "treated and control propensity ranges do not overlap")
    # This declared policy rejects disjoint support and never silently trims the
    # target population. A future trimming policy needs its own typed estimand.
    if treated.size == 0 or controls.size == 0:
        _fail("MATCHING_NO_COMMON_SUPPORT", "common-support trimming removed one treatment arm")
    distances = _logit(probabilities)
    scales = np.std(covariate_matrix, axis=0, ddof=1)
    scales = np.where(scales > 0.0, scales, 1.0)
    available = controls
    capacity = len(treated) if replacement else min(len(treated), len(controls) // request.ratio)
    selected = np.empty((capacity, request.ratio), dtype=np.intp)
    pairs: list[dict[str, Any]] = []
    units = frame[id_column].array
    for row, treated_position in enumerate(map(int, treated)):
        candidates = _nearest_controls(covariate_matrix, scales, distances, treated_position,
                                       available, request.ratio, caliper)
        if len(candidates) < request.ratio:
            _fail(
                "MATCHING_UNMATCHED_TREATED",
                f"a treated unit has {len(candidates)} eligible controls but ratio is {request.ratio} "
                f"({treated.size} treated, {controls.size} controls, replacement={replacement}, caliper={caliper}, "
                "with the caliper measured on standardized covariate distance)",
            )
        selected[row] = available[candidates]
        for control_position in map(int, selected[row]):
            unit = units[control_position]
            if isinstance(unit, (np.integer, np.floating, np.bool_)):
                unit = unit.item()
            pairs.append({"treated_position": treated_position, "control_position": control_position,
                          "control_unit": unit})
        if not replacement:
            available = np.delete(available, candidates)
    if not pairs:
        _fail("MATCHING_UNMATCHED_TREATED", "no treated unit received a match")
    outcomes = frame[outcome_column].to_numpy(dtype=float)
    treated_effects = outcomes[treated] - np.mean(outcomes[selected], axis=1)
    att = float(np.mean(treated_effects))
    matched = np.repeat(treated, request.ratio), selected.ravel()
    balance = _balance(frame, request, treated, controls, matched)
    result = {
        "estimand": "ATT",
        "att": att,
        "matched_treated_count": len(treated_effects),
        "matched_control_count": len(pairs),
        "matched_pairs": pairs,
        "balance": balance["result"],
        "propensity": {"model": "logit", "support_distance": "absolute_logit_difference", "match_distance": "standardized_covariate_euclidean_v1", "min": float(probabilities.min()), "max": float(probabilities.max()), "design_columns": propensity_names},
        "matching_policy": request.to_dict(),
        "trim_applied": False,
        "provenance": {"row_order": "input_position_stable", "tie_policy": request.tie_policy},
        "causal_claim_eligible": bool(balance["result"]["causal_claim_eligible"]),
        "scope": _scope("ATT among supported treated units under declared matching design"),
    }
    return make_matching_result(operation_id="matching.att", status="completed", reason_code="MATCHING_COMPLETED", n_observations=len(frame), result=result)


__all__ = ["MatchingPackError", "assess_balance", "estimate_att"]
