from __future__ import annotations

import math
import sys
from typing import Any

import numpy as np
import pandas as pd
from scipy import special

from ..contracts.model.presentation import tail_fields
from ..contracts.model.result_versions import FIT_POLICY_KEY, fit_policy, full_probability
from ..contracts.model.term_names import require_unique_terms
from ..formula_terms import public_term
from .criteria import penalized_likelihood

# ============================================================
# AUTO-DETECTION (computed from data, dataset-agnostic):
#   - Coefficient rescaling: based on absolute coefficient size
#     to produce interpretable IRR / odds-ratio values
#   - Display estimate formatting: scientific notation for
#     tiny coefficients (|estimate| < 0.001, p < 0.05)
#   - Parameter labels: extracted from fitted model
#
# HARDCODED THRESHOLDS (configurable defaults):
#   _RESCALE_PER_10000 = 1e-5   # |coef| < 1e-5 → per 10,000
#   _RESCALE_PER_1000  = 0.0001  # |coef| < 0.0001 → per 1,000
#   _RESCALE_PER_100   = 0.01    # |coef| < 0.01 → per 100
#   Display estimate: |estimate| < 0.001 and p < 0.05
# ============================================================

_RESCALE_PER_1000_THRESHOLD = 0.0001  # |coef| < this → per-1,000
_RESCALE_PER_100_THRESHOLD = 0.01     # |coef| < this → per-100


def _public_term(label: Any) -> str:
    return public_term(label)


def _json_safe_float(value: Any) -> float | None:
    if pd.isna(value):
        return None
    return float(value)


# A diagnostic plot of the first 500 rows of a 4110-row model is not the
# model's diagnostic plot.  The preview stays bounded for compact surfaces, and
# the full vector is emitted alongside it so plotting describes the analysis
# sample.  The ceiling only exists so a very large model cannot turn one result
# JSON into a multi-megabyte file; past it, plots fall back to the preview and
# say so in their title.
FULL_SEQUENCE_LIMIT = 200_000


def _json_safe_sequence_preview(values: Any, limit: int = 500) -> list[float | None]:
    if limit <= 0:
        return []
    try:
        iterator = iter(values)
    except TypeError:
        return []
    preview: list[float | None] = []
    for _ in range(limit):
        try:
            value = next(iterator)
        except StopIteration:
            break
        preview.append(_json_safe_float(value))
    return preview


def _labelled_values(fitted: Any, name: str) -> dict[str, Any]:
    values = getattr(fitted, name)
    if hasattr(values, "items"):
        pairs = values.items()
    else:
        labels = getattr(getattr(fitted, "model", None), "exog_names", [])
        pairs = zip(labels, values, strict=False)
    items = [(_public_term(label), value) for label, value in pairs]
    require_unique_terms(term for term, _ in items)
    return dict(items)


def _confidence_intervals(fitted: Any) -> tuple[dict[str, float], dict[str, float]]:
    try:
        ci = fitted.conf_int()
        labels = getattr(getattr(fitted, "model", None), "exog_names", None)
        if labels is None:
            labels = [fitted.model.data.param_names[i] for i in range(ci.shape[0])] if hasattr(fitted.model.data, "param_names") else []
        lower: dict[str, float] = {}
        upper: dict[str, float] = {}
        for i in range(ci.shape[0]):
            row = ci.iloc[i] if hasattr(ci, "iloc") else ci[i]
            lo = float(row[0]) if len(row) >= 2 else None
            hi = float(row[1]) if len(row) >= 2 else None
            term = _public_term(labels[i]) if i < len(labels) else f"x{i}"
            if lo is not None:
                lower[term] = lo
            if hi is not None:
                upper[term] = hi
        return lower, upper
    except Exception:
        return {}, {}


def _fitted_scale(model: Any) -> str | None:
    from statsmodels.genmod import families
    from statsmodels.genmod.families import links

    family = getattr(model, "family", None)
    link = getattr(model, "link", None) or getattr(family, "link", None)
    if isinstance(link, links.Probit):
        return "probit_index"
    if isinstance(link, links.Logit) and isinstance(family, families.Binomial):
        return "log_odds"
    if isinstance(link, links.Log) and isinstance(family, (families.Poisson, families.NegativeBinomial)):
        return "log_count"
    return None


def add_effect_ratios(result: dict, scale: str | None, intercept: int | None) -> None:
    """Transform the coefficient and its reported bounds for one unit of the same design column."""
    from math import exp, isfinite

    if not scale:
        return
    result["coefficient_scale"] = scale
    rows = result["coefficients"]
    result["coefficient_roles"] = {term: "intercept" if index == intercept else "slope"
                                   for index, term in enumerate(rows)}
    fields = {"log_odds": ("odds_ratios", "odds_ratio", ""), "log_count": ("irr", "irr", "irr_")}
    if scale not in fields:
        return
    key, estimate, prefix = fields[scale]
    ratios = {}
    for term, row in rows.items():
        if result["coefficient_roles"][term] != "slope":
            continue
        logs = [row.get(name) for name in ("estimate", "ci_lower", "ci_upper")]
        if (not all(type(x) in (int, float) and isfinite(x) for x in logs)
                or not logs[1] <= logs[0] <= logs[2]):
            result.setdefault("warnings", []).append(
                f"No ratio for {term}. A finite estimate and valid limits are required. Check the fit and interval.")
            continue
        try:
            values = [exp(x) for x in logs]
        except OverflowError:
            values = []
        if not values or min(values) <= 0 or not all(map(isfinite, values)):
            result.setdefault("warnings", []).append(f"The ratio for {term} exceeds numeric range. Change its units.")
            continue
        entry = {estimate: values[0], prefix+"ci_lower": values[1], prefix+"ci_upper": values[2], "ratio_unit": 1}
        ratios[term] = entry
        if prefix:
            row.update(entry)
    if ratios:
        result[key] = ratios


def _odds_ratios(
    fitted: Any, params: dict[str, float]
) -> dict[str, dict[str, float | None]]:

    or_dict: dict[str, dict[str, float | None]] = {}
    for term, coef in params.items():
        try:
            or_val = math.exp(float(coef))
            or_dict[term] = {"odds_ratio": round(or_val, 4)}
        except Exception:
            or_dict[term] = {"odds_ratio": None}
    return or_dict


def _incidence_rate_ratios(
    fitted: Any,
    params: dict[str, float],
    ci_lower: dict[str, float],
    ci_upper: dict[str, float],
    pvalues: dict[str, float] | None = None,
    *, unit_irr: bool = False,
) -> dict[str, dict[str, float | None]]:

    irr_dict: dict[str, dict[str, float | None]] = {}
    for idx, (term, coef) in enumerate(params.items()):
        try:
            irr_val = math.exp(float(coef))
            entry: dict[str, float | None] = {}
            p_val = _json_safe_float(pvalues.get(term)) if pvalues is not None else None
            coef_abs = abs(float(coef))
            if not unit_irr and p_val is not None and p_val < 0.05:
                if coef_abs < 1e-5:
                    irr_per_10k = math.exp(10000 * float(coef))
                    pct_change = (irr_per_10k - 1) * 100
                    entry["irr"] = round(irr_per_10k, 6)
                    entry["irr_rescale_hint"] = f"Per 10,000 units: IRR = {irr_per_10k:.4f}"
                    entry["irr_pct_change"] = round(pct_change, 2)
                elif coef_abs < _RESCALE_PER_1000_THRESHOLD:
                    irr_per_1000 = math.exp(1000 * float(coef))
                    pct_change = (irr_per_1000 - 1) * 100
                    entry["irr"] = round(irr_per_1000, 6)
                    entry["irr_rescale_hint"] = f"Per 1,000 units: IRR = {irr_per_1000:.4f}"
                    entry["irr_pct_change"] = round(pct_change, 2)
                elif coef_abs < _RESCALE_PER_100_THRESHOLD:
                    irr_per_100 = math.exp(100 * float(coef))
                    entry["irr"] = round(irr_per_100, 4)
                    entry["irr_rescale_hint"] = f"Per 100 units: IRR = {irr_per_100:.4f}"
                else:
                    entry["irr"] = round(irr_val, 4)
            else:
                entry["irr"] = round(irr_val, 4)
            lo = ci_lower.get(term)
            hi = ci_upper.get(term)
            ci_terms_list = list(ci_lower.keys())
            if lo is None and idx < len(ci_terms_list):
                lo = ci_lower.get(ci_terms_list[idx])
            if hi is None and idx < len(ci_terms_list):
                hi = ci_upper.get(ci_terms_list[idx])
            if lo is not None:
                exp_lo = math.exp(float(lo))
                entry["irr_ci_lower"] = round(exp_lo, 4) if math.isfinite(exp_lo) else None
            else:
                entry["irr_ci_lower"] = None
            if hi is not None:
                exp_hi = math.exp(float(hi))
                entry["irr_ci_upper"] = round(exp_hi, 4) if math.isfinite(exp_hi) else None
            else:
                entry["irr_ci_upper"] = None
            irr_dict[term] = entry
        except Exception:
            irr_dict[term] = {"irr": None, "irr_ci_lower": None, "irr_ci_upper": None}
    return irr_dict


def inference_df(fitted):
    if getattr(fitted, "use_t", getattr(fitted, "debiased", getattr(fitted, "_debiased", False))):
        return getattr(fitted, "df_resid_inference", getattr(fitted, "df_resid", math.nan))


def log_beta_tail(a, b, log_x):
    """Integrate the incomplete beta after u = x exp(-s/a), without rounding x up to one."""
    if not math.isfinite(log_x) or log_x >= 0:
        return math.nan
    rising = special.poch(a, b)
    log_beta = special.gammaln(b) - math.log(rising) if 0 < rising < math.inf else special.betaln(a, b)
    scale = (b-1)*math.exp(log_x)/(-a*math.expm1(log_x))
    if scale >= 1:
        return math.nan
    nodes, weights = special.roots_laguerre(32)
    s = nodes/(1-scale)
    terms = (b-1)*np.log(-np.expm1(log_x-s/a)) + nodes-s
    area = special.logsumexp(terms, b=weights) - math.log1p(-scale)
    return float(a*log_x - math.log(a) - log_beta + area)


def log_tail(value, df):
    if df is None or df == math.inf:
        return math.log(2) + float(special.log_ndtr(-value))
    if not math.isfinite(df) or df <= 0:
        return math.nan
    ratio = float(value)*float(value)/df
    log_x = -math.log1p(ratio) if math.isfinite(ratio) else math.log(df)-2*math.log(value)
    return log_beta_tail(df/2, .5, log_x)


def retain_tail(row, *, df=None, statistic=None):
    p = row.get("p_value")
    if p is None or p >= sys.float_info.min or fit_policy() < 7 or not full_probability():
        return
    if statistic is None:
        se = row.get("std_error")
        if row.get("estimate") is None or not se or se <= 0:
            return
        statistic = row["estimate"] / se
    log_p = log_tail(abs(statistic), df) if statistic and math.isfinite(statistic) else math.nan
    store_log_tail(row, log_p)


def store_log_tail(row, log_p, key="p_value"):
    if not math.isfinite(log_p) or log_p > 0:
        row[key] = None
        row[key + "_display"] = "Unavailable: check the test scale and degrees of freedom."
        return
    p = math.exp(log_p)
    row[key] = p or None
    if p < sys.float_info.min:
        row["log_" + key] = log_p
        row.update(tail_fields(row, key))


def log_joint_tail(statistic, numerator, denominator=None):
    """Upper chi-square or F probability with the leading exponential kept in log units."""
    if numerator == 1:
        return log_tail(math.sqrt(statistic), denominator)
    b = numerator / 2
    if denominator is None:
        x = statistic / 2
        return float(b*math.log(x) - x - special.gammaln(b) + math.log(special.hyperu(1, b+1, x)))
    ratio = float(statistic)*numerator/denominator
    log_x = (-math.log1p(ratio) if math.isfinite(ratio)
             else math.log(denominator)-math.log(statistic)-math.log(numerator))
    return log_beta_tail(denominator/2, b, log_x)


def critical_value(level, df):
    quantile = .5 + level / 2
    return special.ndtri(quantile) if df is None else special.stdtrit(df, quantile)


def two_sided_probability(statistic, df):
    return 2 * (special.ndtr(-abs(statistic)) if df is None else special.stdtr(df, -abs(statistic)))


def format_estimate_string(estimate: float, p_value: float | None) -> str | None:
    """Return scientific notation string for tiny coefficients near zero with p<0.05."""
    if p_value is None:
        return None
    if abs(estimate) < 0.001 and p_value < 0.05:
        return f"{estimate:.2e}"
    return None


_format_estimate_string = format_estimate_string


def _display_fields(entry, probability):
    if probability is not None and (probability if full_probability() else round(probability, 4)) < .001:
        entry["p_value_display"] = "< 0.001"
    if entry.get("estimate") is not None:
        display = format_estimate_string(entry["estimate"], probability)
        if display is not None:
            entry["display_estimate"] = display


def refresh_inference(entry, *, df=None):
    """Only the final fit owns derived statistics and display labels."""
    for key in ("p_value_display", "log_p_value", "display_estimate", "t_value", "z_value", "statistic"):
        entry.pop(key, None)
    if fit_policy() >= 7:
        _display_fields(entry, entry["p_value"])
        retain_tail(entry, df=df)


def _is_poisson_model_id(model_id: str) -> bool:
    return model_id is not None and "poisson" in model_id.lower()


def _is_count_model(fitted: Any, model_id: str) -> bool:
    model = getattr(fitted, "model", None)
    family = getattr(model, "family", None)
    names = {
        type(model).__name__.lower(),
        type(family).__name__.lower(),
    }
    return _is_poisson_model_id(model_id) or any(
        name in {"poisson", "negativebinomial", "negativebinomialp"}
        for name in names
    )


def attach_response_vectors(result, fitted, *, source_rows=None, positions=None, native_mean=False) -> None:
    """Save observations on their response scale and retain their source positions compactly."""
    model = fitted.model
    endog = np.asarray(model.endog, dtype=float)
    count = endog.size
    terms = ", ".join(getattr(model, "exog_names", ()))
    name = getattr(model, "endog_names", result.get("model_id", "outcome"))
    message = f"Cannot align {name} and its predictions for {terms}. Check missing values and refit."
    if not count or endog.shape != (count,) or int(fitted.nobs) != count:
        raise ValueError(message)
    vectors = {}
    if source_rows is None:
        data = getattr(model, "data", None)
        missing = getattr(data, "missing_row_idx", ())
        source_rows = len(data.frame) if hasattr(data, "frame") else count + len(missing)
        if len(missing):
            included = np.ones(source_rows, dtype=bool)
            included[missing] = False
            positions = np.flatnonzero(included)
    if positions is not None:
        positions = np.asarray(positions)
        if (positions.shape != (count,) or positions[0] < 0 or positions[-1] >= source_rows
                or not np.all(positions[1:] > positions[:-1])):
            raise ValueError(message)
    if count != source_rows:
        if positions is None:
            raise ValueError(message)
        included = np.zeros(source_rows, dtype=bool)
        included[positions] = True
        vectors["fitted_row_mask"] = np.packbits(included).tobytes().hex()
    mean = np.asarray(fitted.predict() if native_mean else fitted.predict(which="mean"), dtype=float)
    index = np.asarray(model.exog @ fitted.params if native_mean else fitted.predict(which="linear"), dtype=float)
    if mean.shape != endog.shape or index.shape != endog.shape:
        raise ValueError(message)
    for key, vector in (("fitted_values", mean), ("residuals", endog - mean), ("linear_predictor", index)):
        bad = ~np.isfinite(vector)
        if bad.any():
            first = int(bad.argmax())
            row = int(positions[first]) + 1 if positions is not None else first + 1
            raise ValueError(f"Nonfinite {key} for {name} on {terms} at source row {row}. "
                             "Check the outcome, rescale the predictors and refit.")
        if native_mean and key in ("fitted_values", "residuals"):
            continue
        if count < FULL_SEQUENCE_LIMIT:
            vectors[key] = _json_safe_sequence_preview(vector, limit=count)
            vectors[key + "_preview"] = vectors[key][:500]
        else:
            vectors[key + "_preview"] = _json_safe_sequence_preview(vector)
    result.update(vectors, fitted_values_scale="response", fitted_source_rows=source_rows)
    result[FIT_POLICY_KEY] = fit_policy()


def bind_native_predictions(result, fitted, frame, y, x, kernel):
    """Complete a native response fit only on the kernel's exact estimation sample."""
    from ..contracts.model.presentation import prediction_traits
    from ..data_v2 import borrow_design_columns, complete_case_mask
    from ..postestimation.parquet_sample import sample_fingerprint

    if not prediction_traits(result).intersection(("outcome.binary", "outcome.count")):
        return
    positions = None
    if len(frame) != fitted.nobs:
        mask = complete_case_mask(borrow_design_columns(frame, [y, *x]))
        positions = np.flatnonzero(mask)
        if not kernel or sample_fingerprint(frame.index, positions) != kernel.get("estimation_sample_fingerprint"):
            raise ValueError(f"Cannot align native predictions for {y} on {', '.join(x)}. Check missing rows and refit.")
    attach_response_vectors(result, fitted, source_rows=len(frame), positions=positions, native_mean=True)
    if "information_criteria" in result and kernel and kernel.get("estimation_sample_fingerprint"):
        result["information_criteria"]["sample_fingerprint"] = kernel["estimation_sample_fingerprint"]


def fitted_row_positions(result, source_rows: int, size: int):
    """Return only positions justified by a response packet and the same source length."""
    count = result.get("nobs_subpopulation", result.get("nobs"))
    if (result.get("fitted_source_rows") != source_rows or type(count) is not int
            or not 0 < size <= count <= source_rows):
        return None
    mask = result.get("fitted_row_mask")
    if mask is None:
        return slice(size) if count == source_rows else None
    if not isinstance(mask, str) or len(mask) != 2 * ((source_rows + 7) // 8):
        return None
    try:
        included = np.unpackbits(np.frombuffer(bytes.fromhex(mask), dtype=np.uint8))
    except ValueError:
        return None
    if len(included) < source_rows or included[source_rows:].any() or included.sum() != count:
        return None
    return np.flatnonzero(included)[:size]


def _criteria_reason(fitted, n, p, k, extra, response, measure, llf):
    from math import isfinite

    model = fitted.model
    if not n or response.shape != (n,) or not np.isfinite(response).all():
        return "the fitted observations cannot be verified"
    if (getattr(fitted, "df_resid", None) != n - p or not 0 < p <= k or k != p + extra
            or extra < 0 or getattr(fitted, "scale", 1) != 1):
        return "the independent parameters or the likelihood scale cannot be verified"
    for key in ("freq_weights", "var_weights", "n_trials"):
        if not np.all(np.asarray(getattr(model, key, 1)) == 1):
            return "weights or grouped trials change the likelihood or the sample size"
    if np.any(response < 0) or np.any(response != np.floor(response)) or (measure == "binary" and np.any(response > 1)):
        return f"the outcome is outside the individual {measure} support"
    if llf is None or not isfinite(llf) or not all(map(isfinite, penalized_likelihood(llf, n, k))):
        return "the likelihood or its penalty is not finite"
    return None


def _record_criteria(result, fitted, measure):
    """Include estimated ancillary parameters, excluding fixed offsets and fixed dispersion."""
    from ..postestimation.parquet_sample import sample_fingerprint
    from ..services.completion_products import array_fingerprint

    model = fitted.model
    n = result["nobs"]
    response = np.asarray(getattr(model, "endog", None), dtype=float)
    matrix = getattr(model, "exog", None)
    p = matrix.shape[1] if getattr(matrix, "ndim", 0) == 2 and matrix.shape[0] == n else 0
    extra = int(getattr(model, "k_extra", 0))
    k = np.size(getattr(fitted, "_results", fitted).params)
    llf = result["llf"]
    reason = _criteria_reason(fitted, n, p, k, extra, response, measure, llf)
    if reason:
        name = _public_term(getattr(model, "endog_names", result["model_id"]))
        result.update(llf=None, aic=None, bic=None, criteria_unavailable=(
            f"Log likelihood, AIC and BIC withheld for {name} because {reason}. "
            "Check the response and design or compare predictions on the same observations."))
        return
    result["aic"], result["bic"] = penalized_likelihood(llf, n, k)
    evidence = {
        "basis": "full_log_likelihood", "includes_response_constants": True,
        "measure": measure, "nobs": n,
        "parameter_count": k, "estimated_ancillary": extra,
        "response_fingerprint": array_fingerprint(response),
    }
    labels = getattr(getattr(model, "data", None), "row_labels", None)
    if labels is not None and len(labels) == n:
        evidence["sample_fingerprint"] = sample_fingerprint(labels)
    result["information_criteria"] = evidence


def reported_probability(value):
    return value if value is None or full_probability() else round(value, 6)


def normalize_statsmodels_result(fitted: Any, model_id: str, *, unit_irr: bool = False,
                                 coefficient_scale: str | None = None) -> dict[str, Any]:
    """Set unit_irr for a count ratio and interval per one predictor unit."""
    params = _labelled_values(fitted, "params")
    bse = _labelled_values(fitted, "bse")
    pvalues = _labelled_values(fitted, "pvalues")
    ci_lower, ci_upper = _confidence_intervals(fitted)
    model = getattr(fitted, "model", None)
    scale = (coefficient_scale or _fitted_scale(model)) if fit_policy() >= 5 else None
    native_count = fit_policy() >= 5 and unit_irr and scale is None and getattr(model, "family", None) is None
    if native_count:
        scale = "log_count"
    measure = {"log_count": "count", "log_odds": "binary", "probit_index": "binary"}.get(scale)
    has_pr2 = getattr(fitted, "prsquared", None) is not None
    is_count_model = fit_policy() < 5 and _is_count_model(fitted, model_id)

    coefficients: dict[str, dict[str, Any]] = {}
    for term, estimate in params.items():
        estimate_float = _json_safe_float(estimate)
        p_value = _json_safe_float(pvalues.get(term))
        coef_entry: dict[str, Any] = {
            "estimate": estimate_float,
            "std_error": _json_safe_float(bse.get(term)),
            "p_value": reported_probability(p_value),
            "ci_lower": _json_safe_float(ci_lower.get(term)),
            "ci_upper": _json_safe_float(ci_upper.get(term)),
            "source_id": f"model_results.{model_id}.coefficients.{term}",
        }
        _display_fields(coef_entry, p_value)
        retain_tail(coef_entry, df=inference_df(fitted))
        coefficients[term] = coef_entry

    result: dict[str, Any] = {
        "schema_version": 1,
        **({FIT_POLICY_KEY: fit_policy()} if full_probability() else {}),
        "model_id": model_id,
        "nobs": int(fitted.nobs),
        "r_squared": _json_safe_float(getattr(fitted, "rsquared", None)),
        # Stata's `reg` prints Adj R-squared on every run; omitting it makes a
        # standard reading of the output impossible from Workbench alone.
        "r_squared_adj": _json_safe_float(getattr(fitted, "rsquared_adj", None)),
        "pseudo_r2": _json_safe_float(getattr(fitted, "prsquared", None)),
        "llf": _json_safe_float(getattr(fitted, "llf", None)),
        "aic": None if measure else _json_safe_float(getattr(fitted, "aic", None)),
        "bic": None if measure else _json_safe_float(getattr(fitted, "bic", None)),
    }
    if fit_policy() >= 4 and hasattr(type(getattr(fitted, "_results", fitted)), "resid_response"):
        attach_response_vectors(result, fitted)
        result["coefficients"] = coefficients
    else:
        result["fitted_values_preview"] = _json_safe_sequence_preview(getattr(fitted, "fittedvalues", []))
        result["residuals_preview"] = _json_safe_sequence_preview(getattr(fitted, "resid", []))
        result["coefficients"] = coefficients
        full_fitted = _json_safe_sequence_preview(getattr(fitted, "fittedvalues", []), limit=FULL_SEQUENCE_LIMIT)
        full_residuals = _json_safe_sequence_preview(getattr(fitted, "resid", []), limit=FULL_SEQUENCE_LIMIT)
        if len(full_fitted) < FULL_SEQUENCE_LIMIT:
            result["fitted_values"] = full_fitted
        if len(full_residuals) < FULL_SEQUENCE_LIMIT:
            result["residuals"] = full_residuals

    if fit_policy() >= 5:
        intercept = getattr(getattr(model, "data", None), "const_idx", None)
        if native_count and getattr(model, "exog", None) is not None:
            intercept = 0
        if measure and model is not None:
            _record_criteria(result, fitted, measure)
        add_effect_ratios(result, scale, intercept)
    elif has_pr2 or is_count_model:
        if is_count_model:
            count_irr = _incidence_rate_ratios(fitted, params, ci_lower, ci_upper, pvalues=pvalues, unit_irr=unit_irr)
            if count_irr:
                result["irr"] = count_irr
                for term, irr_data in count_irr.items():
                    if term in coefficients:
                        coefficients[term]["irr"] = irr_data.get("irr")
                        coefficients[term]["irr_ci_lower"] = irr_data.get("irr_ci_lower")
                        coefficients[term]["irr_ci_upper"] = irr_data.get("irr_ci_upper")
        elif has_pr2:
            odds_or = _odds_ratios(fitted, params)
            if odds_or:
                result["odds_ratios"] = odds_or
    return result
