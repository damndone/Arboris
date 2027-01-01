"""How a model runtime hands its inference kernel to the estimation stage.

Most fitted objects expose ``params`` and ``cov_params()`` and the stage
extracts the kernel itself. A runtime records one explicitly when the fitted
object is not returned, or when its parameter names differ from the names the
result packet reports (an ordered model's relabelled cut-points, a multinomial
model's ``category:term`` keys).
"""

from __future__ import annotations

import math
from typing import Any

from ..contracts.model.inference_kernel import build_inference_kernel, validate_inference_kernel

_KEY = "_inference_kernels"


def record_inference_kernel(ctx: Any, kernel: dict[str, Any]) -> None:
    validate_inference_kernel(kernel)
    ctx.artifacts.setdefault(_KEY, {})[kernel["model_id"]] = kernel


def record_single_estimate_kernel(
    ctx: Any,
    *,
    model_id: str,
    model_type: str,
    name: str,
    estimate: Any,
    std_error: Any,
    nobs: int,
    reason: str | None = None,
) -> None:
    """A one-parameter kernel for estimators that report a single aggregate.

    Aggregated treatment-effect estimators report one headline estimate and its
    standard error, not a coefficient vector with a joint covariance. A 1x1
    kernel is exact for that estimate; building a larger one from separate
    standard errors would invent zero covariances, so this stops at one.
    Nothing is recorded when the standard error is missing, and the stage then
    states that post-estimation is unavailable.
    """
    if std_error is None and reason:
        from ..contracts.model.inference_kernel import unavailable_inference_kernel
        record_inference_kernel(ctx, unavailable_inference_kernel(
            model_id=model_id, model_type=model_type, nobs=nobs, reason=reason))
        return
    try:
        value, se = float(estimate), float(std_error)
    except (TypeError, ValueError):
        return
    if not (math.isfinite(value) and math.isfinite(se) and se >= 0):
        return
    record_inference_kernel(
        ctx,
        build_inference_kernel(
            model_id=model_id,
            model_type=model_type,
            param_names=[name],
            params=[value],
            vcov=[[se * se]],
            reference_distribution="z",
            df_resid=None,
            loglik=None,
            nobs=nobs,
            covariance_estimator=None,
            unavailable={"loglik": "This estimator aggregates effects; it is not fitted by maximum likelihood."},
        ),
    )


def recorded_inference_kernel(ctx: Any, model_id: str) -> dict[str, Any] | None:
    recorded = ctx.artifacts.get(_KEY)
    return recorded.get(model_id) if isinstance(recorded, dict) else None


class InconsistentInference(ValueError):
    code = "INCONSISTENT_INFERENCE"
    impact = "Model results and downstream claims cannot be verified."

    def __init__(self, model_id, term, problem):
        self.evidence = {"model_id": model_id, "term": term, "inconsistency": problem}
        super().__init__(f"Cannot verify {term} in {model_id}. {problem} "
                         "Check the sample, model settings and units, then refit or verify independently.")


def verify_final_inference(primary, kernel, *, configured=False):
    """Block contradictory new results before either coefficient or covariance records become visible."""
    from ..contracts.model.result_versions import FIT_POLICY_KEY, fit_policy, full_probability

    rows = primary.get("coefficients")
    if fit_policy() < 7 or not full_probability():
        return
    from ..contracts.model.presentation import tail_fields
    from ..econometrics.normalize import critical_value, format_estimate_string, log_tail, two_sided_probability

    model = kernel["model_id"]
    names = kernel["param_names"]
    configured = configured or "inference_config" in primary or "inference_config_fingerprint" in primary
    if FIT_POLICY_KEY not in primary and not (configured and names):
        return
    terms = ", ".join(names) or model
    if primary.get(FIT_POLICY_KEY) != fit_policy() or (
            kernel["interfaces"] and kernel.get(FIT_POLICY_KEY) != fit_policy()):
        raise InconsistentInference(model, terms, "The fit version disagrees with the active analysis.")
    estimates = dict(zip(names, kernel["params"], strict=True))
    matrix = kernel["vcov"]
    variance = {name: matrix[i][i] for i, name in enumerate(kernel["vcov_param_names"] or ())}
    evidence = primary.get("covariance_evidence", {})
    if not isinstance(evidence, dict):
        raise InconsistentInference(model, terms, "Invalid inference record.")
    if configured and estimates:
        if not evidence or evidence != primary.get("inference_config") or primary.get("model_id") != model:
            raise InconsistentInference(model, terms, "The model and its declared inference settings disagree.")
        law = kernel["reference_distribution"]
        method_name = "normal_z" if law == "z" else law
        if (evidence.get("p_value_method") != method_name or evidence.get("confidence_interval_method") != method_name
                or evidence.get("inference_distribution") != ("normal" if law == "z" else law)
                or evidence.get("use_t") is not (law == "t") or evidence.get("df_method") != kernel["df_method"]
                or law == "t" and evidence.get("effective_df") != kernel["df_resid"]):
            raise InconsistentInference(model, terms, "The test reference or degrees of freedom disagree.")
        level, alpha = evidence.get("confidence_level"), evidence.get("alpha")
        if (not all(type(x) in (float, int) and 0 < x < 1 for x in (level, alpha)) or level + alpha != 1):
            raise InconsistentInference(model, terms, "The confidence level and significance threshold disagree.")
    method = evidence.get("p_value_method")
    if method == "normal_z":
        method = "z"
    reference = kernel["reference_distribution"]
    df = kernel["df_resid"] if reference == "t" else None
    if estimates and primary.get("nobs") != kernel["nobs"]:
        raise InconsistentInference(model, ", ".join(names), "The sample sizes disagree.")
    critical = None
    if estimates and (method is not None or evidence.get("confidence_interval_method")):
        if not isinstance(rows, dict) or set(rows) != set(names):
            missing = set(names).symmetric_difference(rows or {}) if isinstance(rows, dict) else names
            raise InconsistentInference(model, ", ".join(sorted(missing)), "The reported and fitted terms disagree.")
        if method != reference or df is not None and evidence.get("effective_df", df) != df:
            raise InconsistentInference(model, ", ".join(names), "The test distribution or degrees of freedom disagree.")
        if evidence.get("covariance_estimator") != kernel["covariance_estimator"] or (
                primary.get("covariance_estimator") != kernel["covariance_estimator"]):
            raise InconsistentInference(model, ", ".join(names), "The covariance estimators disagree.")
        level = evidence.get("confidence_level")
        if level is not None:
            if not isinstance(level, (float, int)) or not 0 < level < 1:
                raise InconsistentInference(model, ", ".join(names), "Invalid confidence level.")
            critical = critical_value(level, df)
    if not isinstance(rows, dict):
        return
    for term, row in rows.items():
        if not isinstance(row, dict) or "estimate" not in row:
            if term in estimates:
                raise InconsistentInference(model, term, "Missing coefficient.")
            continue
        value, se, p = (row.get(key) for key in ("estimate", "std_error", "p_value"))
        lo, hi = row.get("ci_lower"), row.get("ci_upper")
        for field, number in (("estimate", value), ("standard error", se), ("probability", p),
                              ("lower limit", lo), ("upper limit", hi)):
            if number is not None and (isinstance(number, bool) or not isinstance(number, (int, float))
                                       or not math.isfinite(number)):
                raise InconsistentInference(model, term, f"Invalid {field}.")
        if term in estimates and value != estimates[term]:
            raise InconsistentInference(model, term, "The estimate disagrees with the fitted parameter.")
        if se is None and critical is not None and term in variance:
            raise InconsistentInference(model, term, "Missing standard error for the reported covariance.")
        if se is not None and (se < 0 or term in variance and (variance[term] < 0 or
                not math.isclose(se, math.sqrt(variance[term]), rel_tol=16*math.ulp(1.)))):
            raise InconsistentInference(model, term, "The standard error disagrees with the covariance.")
        if lo is not None and hi is not None and (lo > hi or
                method in ("t", "z") and value is not None and not lo <= value <= hi):
            raise InconsistentInference(model, term, "The confidence limits disagree with the estimate.")
        if critical is not None and se:
            width = critical * se
            lower, upper = value - width, value + width
            if lower != upper or lo is not None or hi is not None:
                rounding = 16 * math.ulp(max(abs(value), width))
                if lo is None or hi is None or abs(lo-lower) > rounding or abs(hi-upper) > rounding:
                    raise InconsistentInference(model, term, "The interval disagrees with the final standard error.")
        if p is not None and not 0 <= p <= 1:
            raise InconsistentInference(model, term, "The probability is outside [0, 1].")
        label = row.get("p_value_display")
        logged = row.get("log_p_value")
        if label is not None and not isinstance(label, str):
            raise InconsistentInference(model, term, "Invalid probability label.")
        if logged is not None:
            fields = tail_fields(row)
            if not fields or label != fields["p_value_display"] or not se or value is None or not value:
                raise InconsistentInference(model, term, "The log probability disagrees with the displayed bound.")
            if term in estimates and not math.isclose(logged, log_tail(abs(value / se), df), rel_tol=16*math.ulp(1.)):
                raise InconsistentInference(model, term, "The log probability disagrees with the test statistic.")
        elif label and (p is not None or not label.startswith("Unavailable")):
            if label != "< 0.001" or p is None or p >= .001:
                raise InconsistentInference(model, term, "The displayed threshold disagrees with the probability.")
        if row.get("display_estimate") is not None and (value is None or
                row["display_estimate"] != format_estimate_string(value, 0. if logged is not None else p)):
            raise InconsistentInference(model, term, "The displayed coefficient disagrees with the estimate.")
        if term not in estimates or not se or logged is not None or method not in ("t", "z"):
            continue
        statistic = abs(value / se)
        expected = two_sided_probability(statistic, df)
        if p is None or p == 0 or not math.isclose(p, expected, rel_tol=16*math.ulp(1.)):
            raise InconsistentInference(model, term, "The probability disagrees with the final test.")
        level = evidence.get("confidence_level")
        if level and lo is not None and hi is not None and lo < hi and lo != 0 and hi != 0:
            if abs(p-(1-level)) > 16*math.ulp(1.) and (lo < 0 < hi) != (p > 1-level):
                raise InconsistentInference(model, term, "The confidence interval and two-sided test disagree.")
