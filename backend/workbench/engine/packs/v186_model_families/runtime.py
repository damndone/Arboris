from __future__ import annotations

from collections.abc import Mapping
from copy import copy
import math
from typing import Any

import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy import linalg, stats

from .... import native_io
from ....artifacts import register_artifact, write_json
from ....contracts.model.v186_model_families import (
    MultinomialResultContract,
    OrdinalDiagnosticsContract,
    OrdinalResultContract,
    QuantileRegressionResultContract,
    SurvivalEvidenceContract,
    validation_payload,
)
from ....contracts.model.multinomial_logit import MultinomialLogitRequest
from ....contracts.model.ordered_logit import OrderedLogitRequest
from ....contracts.model.quantile_regression import QuantileRegressionRequest
from ....contracts.model.survival import SurvivalCoxRequest
from ....contracts.common.envelope import ContractError as TypedContractError
from ....contracts.model.inference_kernel import kernel_from_fitted
from ....contracts.model.result_versions import fit_policy
from ....contracts.model.term_names import require_unique_terms
from ....checks.fit_checks import nominal_rows, ordered_rows, refuse_separated, require_risk_overlap, undefined_columns
from ....column_types import LOSSY, version_in_force
from ....data_v2 import complete_case_mask, group_slices
from ....econometrics.normalize import inference_df, retain_tail
from ....econometrics.fit_support import (
    checked_likelihood, column_scales, far_from_one, fit_at_optimum, in_original_units, linear_covariance,
    interval_collapsed, linear_origins, linear_parameters, note_rescaled, numeric_predictors, relative_frame,
)
from ....model_options import ModelOptionsContract, OptionHint
from ...inference_kernels import record_inference_kernel
from ...registry import ModelHandler, ModelOptionsValidationError


MODEL_OPTIONS_VERSION = "v1.8.6"
QUANTILE_ITERATIONS = 1000


def _options_contract(name: str) -> ModelOptionsContract:
    return ModelOptionsContract(
        producer_version=MODEL_OPTIONS_VERSION,
        input_contract_version=f"workbench.{name}.options.v1",
    )


def _validate_mapping(options: Mapping[str, Any], *, allowed: set[str], required: set[str] | None = None) -> None:
    unknown = sorted(set(options) - allowed)
    if unknown:
        raise ModelOptionsValidationError(
            "MODEL_OPTIONS_UNKNOWN_FIELD",
            f"model options contain unknown field(s): {', '.join(unknown)}",
            {"unknown_fields": unknown},
        )
    missing = sorted((required or set()) - set(options))
    if missing:
        raise ModelOptionsValidationError(
            "MODEL_OPTIONS_REQUIRED_FIELD",
            f"model options require: {', '.join(missing)}",
            {"required_fields": missing},
        )


class _ChoiceHint(OptionHint):
    OPTIMIZER = "Choose bfgs or lbfgs for optimizer."
    LINK = "Choose logit or probit for link."
    ORDER = "Set outcome_order to a list of at least three unique non-empty labels."
    ITERATIONS = "Set maxiter to an integer between 50 and 5000."
    BASE = "Set base_category to a string label."


def validate_ordinal_options(options: Mapping[str, Any]) -> None:
    _validate_mapping(options, allowed={"optimizer", "maxiter", "link", "outcome_order"})
    if "optimizer" in options and options["optimizer"] not in ("bfgs", "lbfgs"):
        raise ModelOptionsValidationError("ORDINAL_OPTIMIZER_INVALID", _ChoiceHint.OPTIMIZER)
    if "link" in options and options["link"] not in ("logit", "probit"):
        raise ModelOptionsValidationError("ORDINAL_LINK_INVALID", _ChoiceHint.LINK)
    if "outcome_order" in options:
        order = options["outcome_order"]
        if (
            not isinstance(order, list)
            or len(order) < 3
            or any(not isinstance(level, str) or not level for level in order)
            or len(set(order)) != len(order)
        ):
            raise ModelOptionsValidationError("ORDINAL_OUTCOME_ORDER_INVALID", _ChoiceHint.ORDER)
    if "maxiter" in options and (not isinstance(options["maxiter"], int) or not 50 <= options["maxiter"] <= 5000):
        raise ModelOptionsValidationError("ORDINAL_MAXITER_INVALID", _ChoiceHint.ITERATIONS)
    try:
        OrderedLogitRequest.from_mapping(options)
    except TypedContractError as exc:
        raise ModelOptionsValidationError("ORDINAL_REQUEST_INVALID", f"ordinal_logit request rejected: {exc}") from exc


def validate_multinomial_options(options: Mapping[str, Any]) -> None:
    _validate_mapping(options, allowed={"maxiter", "base_category"})
    if "maxiter" in options and (not isinstance(options["maxiter"], int) or not 50 <= options["maxiter"] <= 5000):
        raise ModelOptionsValidationError("MULTINOMIAL_MAXITER_INVALID", _ChoiceHint.ITERATIONS)
    if "base_category" in options and not isinstance(options["base_category"], str):
        raise ModelOptionsValidationError("MULTINOMIAL_BASE_CATEGORY_INVALID", _ChoiceHint.BASE)
    try:
        MultinomialLogitRequest.from_mapping(options)
    except TypedContractError as exc:
        raise ModelOptionsValidationError("MULTINOMIAL_REQUEST_INVALID", f"multinomial_logit request rejected: {exc}") from exc


def validate_survival_options(options: Mapping[str, Any]) -> None:
    if "event_column" not in options or options.get("event_column") in (None, ""):
        raise ModelOptionsValidationError(
            "SURVIVAL_EVENT_REQUIRED",
            "survival model options require event_column",
            {"required_fields": ["event_column"]},
        )
    _validate_mapping(options, allowed={"event_column", "group_column", "entry_column", "ties"})
    for key in ("event_column", "group_column", "entry_column"):
        if key in options and (not isinstance(options[key], str) or not options[key]):
            raise ModelOptionsValidationError("SURVIVAL_COLUMN_INVALID", f"{key} must be a non-empty column name")
    if options.get("ties", "breslow") not in {"breslow", "efron"}:
        raise ModelOptionsValidationError("SURVIVAL_TIES_INVALID", "survival ties must be breslow or efron")
    try:
        SurvivalCoxRequest.from_mapping(options)
    except TypedContractError as exc:
        raise ModelOptionsValidationError("SURVIVAL_REQUEST_INVALID", f"survival_cox request rejected: {exc}") from exc


def validate_quantile_options(options: Mapping[str, Any]) -> None:
    _validate_mapping(options, allowed={"quantiles", "bootstrap_reps", "random_state"})
    quantiles = options.get("quantiles", [0.25, 0.5, 0.75])
    if not isinstance(quantiles, list) or not quantiles or any(not isinstance(q, (int, float)) or not 0 < float(q) < 1 for q in quantiles):
        raise ModelOptionsValidationError("QUANTILES_INVALID", "quantiles must be a non-empty list of values strictly between 0 and 1")
    if len(set(float(q) for q in quantiles)) != len(quantiles) or len(quantiles) > 7:
        raise ModelOptionsValidationError("QUANTILES_INVALID", "quantiles must be unique and contain at most seven values")
    reps = options.get("bootstrap_reps", 0)
    if not isinstance(reps, int) or not 0 <= reps <= 1000:
        raise ModelOptionsValidationError("QUANTILE_BOOTSTRAP_INVALID", "bootstrap_reps must be an integer between 0 and 1000")
    if "random_state" in options and (not isinstance(options["random_state"], int) or options["random_state"] < 0):
        raise ModelOptionsValidationError("QUANTILE_RANDOM_STATE_INVALID", "random_state must be a non-negative integer")
    try:
        QuantileRegressionRequest.from_mapping(options)
    except TypedContractError as exc:
        raise ModelOptionsValidationError("QUANTILE_REQUEST_INVALID", f"quantile_regression request rejected: {exc}") from exc


def _frame(
    ctx: Any, y: str, x: list[str], extra: list[str] | None = None,
) -> tuple[pd.DataFrame, pd.Series, pd.DataFrame, np.ndarray]:
    frame = ctx.data.frame
    extra_columns = list(extra or [])
    missing = [column for column in [y, *x, *extra_columns] if column not in frame.columns]
    if missing:
        raise ValueError(f"MODEL_INPUT_COLUMN_MISSING: {', '.join(missing)}")
    selected = frame[list(dict.fromkeys([y, *x, *extra_columns]))]
    keep = complete_case_mask(selected)
    selected = selected.iloc[keep]
    if len(selected) < max(20, len(x) + 5):
        if fit_policy() >= 7:
            raise ValueError(f"MODEL_INPUT_TOO_SMALL_FOR_MODEL_FAMILY: {len(selected)} complete rows for "
                             f"{', '.join(selected.columns)}. Check for missing values or supply at least "
                             f"{max(20, len(x) + 5)} complete observations.")
        raise ValueError("MODEL_INPUT_TOO_SMALL_FOR_MODEL_FAMILY")
    require_unique_terms(x)
    target = selected[y]
    exog = numeric_predictors(selected, x)
    return selected, target, exog, keep


def _json_safe(value: Any) -> Any:
    # A 200,000-row Cox packet is 1.8 million nested builtins: walk dicts and lists natively.
    kind = type(value)
    if kind is dict or kind is list:
        return native_io.json_safe(value, _json_safe_reference)
    return _json_safe_reference(value)


def _json_safe_reference(value: Any) -> Any:
    kind = type(value)
    if kind is float:
        return value if math.isfinite(value) else None
    if kind is str or kind is int or kind is bool or value is None:
        return value
    if kind is dict:
        return {str(key): _json_safe(item) for key, item in value.items()}
    if kind is list:
        return [_json_safe(item) for item in value]
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    if isinstance(value, np.ndarray):
        if value.ndim == 1 and value.dtype.kind in "fiub":
            # Numeric arrays need no walk per item; a 100,000-row residual column spent 3 s here.
            items = value.tolist()
            if value.dtype.kind != "f" or np.isfinite(value).all():
                return items
            return [item if np.isfinite(item) else None for item in items]
        return [_json_safe(item) for item in value.tolist()]
    if isinstance(value, pd.Series):
        return [_json_safe(item) for item in value.tolist()]
    if isinstance(value, pd.DataFrame):
        return [_json_safe(item) for item in value.to_dict(orient="records")]
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def _validation_metadata(model_type: str) -> dict[str, str]:
    """What this family was checked against, read from the declaration table.

    Per family rather than one constant: v1.8.7's A3 oracles put the four on
    three different footings, and a shared flag could only be right for one of
    them.
    """
    return validation_payload(model_type)


def _exp_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        with np.errstate(over="ignore", under="ignore"):
            result = float(np.exp(float(value)))
        if fit_policy() >= 7 and result == 0:
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    return _json_safe(result)


def _fit_stats(result: Any, names: list[str]) -> dict[str, dict[str, Any]]:
    require_unique_terms(names)
    params = np.asarray(result.params, dtype=float).reshape(-1)
    bse = np.asarray(getattr(result, "bse", np.full_like(params, np.nan)), dtype=float).reshape(-1)
    pvalues = np.asarray(getattr(result, "pvalues", np.full_like(params, np.nan)), dtype=float).reshape(-1)
    try:
        intervals = np.asarray(result.conf_int(), dtype=float)
    except Exception:
        intervals = np.full((len(params), 2), np.nan)
    rows = {
        name: {
            "estimate": _json_safe(params[index]),
            "std_error": _json_safe(bse[index]) if index < len(bse) else None,
            "p_value": _json_safe(pvalues[index]) if index < len(pvalues) else None,
            "ci_lower": _json_safe(intervals[index, 0]) if index < len(intervals) else None,
            "ci_upper": _json_safe(intervals[index, 1]) if index < len(intervals) else None,
        }
        for index, name in enumerate(names)
    }
    for row in rows.values():
        retain_tail(row, df=inference_df(result))
    return rows


def _persist_packet(
    env: Any, artifact_id: str, relative: str, payload: Mapping[str, Any], *,
    artifact_type: str = "model_diagnostic", normalize_json: bool = True,
) -> None:
    path = env.run_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, _json_safe(dict(payload)) if normalize_json else payload)
    register_artifact(env.run_root, artifact_id, path, artifact_type, "model_families", ["cleaned_dataset"])


def _marginal_probability_effects(model: Any, params: Any, exog: pd.DataFrame, names: list[str], categories: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name in names:
        scale = column_scales(exog[[name]])
        smallest = 1e-4 * float(scale[0]) if version_in_force() != LOSSY and scale[0] < 1 and far_from_one(scale) else 1e-4
        step = max(float(exog[name].std()) * 0.01, smallest)
        plus = exog.copy()
        minus = exog.copy()
        plus[name] += step
        minus[name] -= step
        effect = (np.asarray(model.predict(params, exog=plus)) - np.asarray(model.predict(params, exog=minus))) / (2 * step)
        rows.append({"variable": name, "average_effect_by_category": {category: float(effect[:, index].mean()) for index, category in enumerate(categories)}})
    return rows


def _ordered_categories(target: pd.Series, raw: pd.Series, options: Mapping[str, Any]) -> list[str]:
    observed = set(raw.unique().tolist())
    requested = options.get("outcome_order")
    if requested is not None:
        order = [str(level) for level in requested]
        if set(order) != observed:
            raise ModelOptionsValidationError(
                "ORDINAL_OUTCOME_ORDER_MISMATCH",
                "outcome_order must contain every observed ordered outcome level exactly once",
                {"outcome_order": order, "observed_levels": sorted(observed)},
            )
        return order
    if isinstance(target.dtype, pd.CategoricalDtype) and target.dtype.ordered:
        return [str(level) for level in target.cat.categories if str(level) in observed]
    numeric = pd.to_numeric(target, errors="coerce")
    if numeric.notna().all():
        ordered = [str(value) for value in sorted(numeric.unique().tolist())]
        if fit_policy() >= 3 and (missing := observed.difference(ordered)):
            examples = ", ".join(repr(level) for level in sorted(missing)[:5])
            raise ValueError(f"Numeric ordering of {target.name!r} would lose original levels such as {examples}. "
                             "Set outcome_order with the exact labels or recode the levels before fitting.")
        return ordered
    return sorted(observed)


def _record_kernel(ctx: Any, fitted: Any, *, model_id: str, model_type: str, nobs: int, names: list[str]) -> None:
    """Hand the estimation stage a kernel named the way this packet names terms."""
    kernel = kernel_from_fitted(fitted, model_id=model_id, model_type=model_type, nobs=nobs, param_names=names)
    if kernel is not None:
        record_inference_kernel(ctx, kernel)


def _probability_columns(probabilities, model_categories):
    """Keep each fitted probability column bound to its internal category, regardless of public order."""
    return dict(zip(model_categories, probabilities.T, strict=True))


def _ordinal_probability_rows(probabilities, categories):
    rows = native_io.column_records(_probability_columns(probabilities, categories), null_nonfinite=True)
    for index, row in enumerate(rows):
        rows[index] = {"row": index, "probabilities": row}
    return rows


_LOG_DENSITY_SLOPES = {"norm": np.negative, "logistic": lambda z: -np.tanh(z / 2)}


def _ordered_score(model, point, *, curvature=True):
    """Log likelihood, score and observed information for ordered slopes and cuts."""
    x, codes, p = model.exog, model.endog, model.k_vars
    cuts = np.r_[-np.inf, point[p:], np.inf]
    eta = x @ point[:p]
    low, high = cuts[codes] - eta, cuts[codes + 1] - eta
    left_tail = low < 0
    dist = model.distr
    upper = dist.logcdf(np.where(left_tail, high, -low))
    lower = dist.logcdf(np.where(left_tail, low, -high))
    logp = upper + np.log(-np.expm1(lower - upper))
    left, right = -np.exp(dist.logpdf(low) - logp), np.exp(dist.logpdf(high) - logp)

    def by_cut(below, above):
        return np.bincount(codes, below)[1:] + np.bincount(codes, above)[:-1]

    score = np.r_[-(x.T @ (left + right)), by_cut(left, right)]
    if not curvature:
        return logp.sum(), score

    log_slope = _LOG_DENSITY_SLOPES[dist.name]

    def diagonal(z, contribution):
        finite = np.where(np.isfinite(z), z, 0.0)
        return contribution * (contribution - log_slope(finite))

    ll, rr, lr = diagonal(low, left), diagonal(high, right), left * right
    lo, hi = ll + lr, rr + lr
    information = np.empty((len(point), len(point)))
    information[:p, :p] = (x.T * (lo + hi)) @ x
    for index, column in enumerate(x.T):
        information[index, p:] = -by_cut(lo * column, hi * column)
    information[p:, :p] = information[:p, p:].T
    off = np.bincount(codes, lr)[1:-1]
    information[p:, p:] = np.diag(by_cut(ll, rr)) + np.diag(off, -1) + np.diag(off, 1)
    return logp.sum(), score, information


def _ordered_newton(model, point, remaining):
    """Start at the requested optimizer's answer. Only take steps that keep every cut in order."""
    for iteration in range(remaining + 1):
        likelihood, score, information = _ordered_score(model, point)
        factor = linalg.cho_factor(information)
        covariance = linalg.cho_solve(factor, np.eye(len(point)))
        if np.max(np.abs(score) * np.sqrt(covariance.diagonal())) <= 1e-12:
            return point, covariance
        if iteration == remaining:
            break
        step = linalg.cho_solve(factor, score)
        while True:
            trial = point + step
            if np.array_equal(point, trial):
                return point, covariance
            if (np.diff(trial[model.k_vars:]) > 0).all():
                next_ll, next_score = _ordered_score(model, trial, curvature=False)
                rounded = abs(next_ll - likelihood) <= 4 * np.spacing(abs(likelihood))
                if next_ll > likelihood or (rounded and np.linalg.norm(next_score) < np.linalg.norm(score)):
                    point = trial
                    break
            step *= 0.5
    raise ValueError("Iteration limit reached before the likelihood was stationary")


def _restore_ordered(fitted, original, point, covariance, center, scales):
    """Certify the estimates after rounding and expressing them in the user's units."""
    p = original.k_vars
    gaps = np.diff(point[p:])
    held = np.r_[point[:p] / scales, point[p] + (center / scales) @ point[:p], np.log(gaps)]
    cuts = original.transform_threshold_params(held)[1:-1]
    transform = np.eye(len(point))
    transform[:p, :p] /= scales
    transform[p:, :p] = center / scales
    cut_covariance = transform @ covariance @ transform.T
    ll, score = _ordered_score(original, np.r_[held[:p], cuts], curvature=False)
    errors = np.sqrt(cut_covariance.diagonal())
    if not (np.isfinite(ll) and np.isfinite(cut_covariance).all() and (errors > 0).all()
            and np.max(np.abs(score) * errors) < 1e-8):
        raise ValueError("Precision was lost in the original units")
    transform[p + 1:] = np.diff(transform[p:], axis=0) / gaps[:, None]
    result = fitted._results
    result.params = held
    result.normalized_cov_params = transform @ covariance @ transform.T
    result.cov_params_default = result.normalized_cov_params
    result.cut_covariance = cut_covariance
    result.model = original
    result._cache = {"llf": ll}
    return fitted


def _refined_ordered(model, settings):
    """Refine the statsmodels fit with the same optimizer budget and native array operations."""
    from statsmodels.miscmodels.ordinal_model import OrderedModel

    x = model.exog
    names = model.exog_names[:model.k_vars]
    center = np.where((x.min(axis=0) > 0) | (x.max(axis=0) < 0), x[0], 0.0)
    shifted = x - center if center.any() else x
    scales = column_scales(shifted)
    if far_from_one(scales):
        note_rescaled(names, scales)
        shifted = shifted / scales
    else:
        scales.fill(1)
    prepared = model if shifted is x else OrderedModel(model.endog, shifted, distr=model.distr, hasconst=False)
    remaining = settings["maxiter"]

    def count_iteration(_):
        nonlocal remaining
        remaining -= 1

    try:
        fitted = prepared.fit(**settings, callback=count_iteration, skip_hessian=True)
        initial = np.r_[np.asarray(fitted.params)[:model.k_vars],
                        prepared.transform_threshold_params(fitted.params)[1:-1]]
        with np.errstate(over="raise", divide="raise", invalid="raise"):
            point, covariance = _ordered_newton(prepared, initial, remaining)
            return _restore_ordered(fitted, model, point, covariance, center, scales)
    except (ValueError, ArithmeticError, np.linalg.LinAlgError) as exc:
        raise ValueError(f"Could not verify the ordered likelihood optimum for {', '.join(names)}. "
                         f"{exc}. Center or rescale the named columns and check for sparse levels.") from exc


def _fit_ordered(codes: np.ndarray, exog: pd.DataFrame, link: str, options: Mapping[str, Any]) -> tuple[Any, Any]:
    """Fit on rescaled columns when one is over 256 times larger or smaller than one: the optimizer stops on an
    absolute gradient, and the derivatives behind the standard errors step each slope by at least 1e-5."""
    from statsmodels.miscmodels.ordinal_model import OrderedModel

    settings = {"method": str(options.get("optimizer", "bfgs")), "maxiter": int(options.get("maxiter", 500)), "disp": False}
    if fit_policy() >= 3 and version_in_force() != LOSSY:
        model = OrderedModel(codes, exog, distr=link, hasconst=False)
        return model, _refined_ordered(model, settings)
    scales = column_scales(exog)
    if version_in_force() == LOSSY or not far_from_one(scales):
        model = OrderedModel(codes, exog, distr=link)
        return model, model.fit(**settings)
    fitted = OrderedModel(codes, exog / scales, distr=link).fit(**settings)
    model = OrderedModel(codes, exog, distr=link, hasconst=False)
    return model, in_original_units(fitted, model, np.r_[scales, np.ones(len(fitted.params) - len(scales))])


def _at_cut_points(fitted: Any, slopes: int) -> Any:
    """The same fit with its thresholds stated as cut points, by the delta method.

    The optimizer keeps the thresholds in order by holding each one after the first as the log of its distance from
    the one before. Those are not cut points, and neither are their standard errors, intervals or tests.
    """
    results = copy(getattr(fitted, "_results", fitted))
    cache = {"llf": fitted.llf} if fit_policy() >= 2 else {}
    held = np.asarray(results.params, dtype=float)
    distances = np.r_[1.0, np.exp(held[slopes + 1:])]
    results.params = np.r_[held[:slopes], np.cumsum(np.r_[held[slopes], distances[1:]])]
    results.cov_params_default = getattr(results, "cut_covariance", None)
    if results.cov_params_default is None:
        change = np.eye(len(held))
        change[slopes:, slopes:] = np.tril(np.ones((len(distances), len(distances)))) * distances
        results.cov_params_default = change @ np.asarray(fitted.cov_params()) @ change.T
    results.normalized_cov_params = results.cov_params_default
    results._cache = cache
    return results


def _check_slopes(exog: pd.DataFrame, absorbed: str, label: str = "") -> None:
    design = exog.to_numpy(dtype=float)
    invalid = ~np.isfinite(design).all(axis=0)
    if invalid.any():
        raise ValueError(f"Nonfinite {label}predictors in {', '.join(exog.columns[invalid])}. "
                         "Correct those observations before fitting.")
    undefined = undefined_columns(design, has_cut_points=True)
    if undefined:
        raise ValueError(f"Collinear {label}predictors: {', '.join(exog.columns[undefined])}. "
                         f"The slopes are not unique because {absorbed}. "
                         "Remove redundant columns or use independent predictors.")


def fit_ordinal(ctx: Any, env: Any) -> tuple[str, dict[str, Any], Any]:
    frame, target, exog, _ = _frame(ctx, ctx.artifacts["_normalized_y"], ctx.artifacts["_normalized_x"])
    options = dict(ctx.artifacts.get("_model_options") or {})
    labels = target.astype(str)
    categories = _ordered_categories(target, labels, options)
    if len(categories) < 3:
        raise ValueError("ORDINAL_OUTCOME_REQUIRES_AT_LEAST_THREE_ORDERED_LEVELS")
    codes = pd.Categorical(labels, categories=categories, ordered=True).codes
    del labels
    link = str(options.get("link", "logit"))
    threshold_labels = [
        f"{categories[position]}/{categories[position + 1]}"
        for position in range(len(categories) - 1)
    ]
    if fit_policy() >= 2:
        require_unique_terms([*exog.columns, *threshold_labels])
        _check_slopes(exog, "the cut points absorb any constant", "ordered ")
    refuse_separated("The ordered model", ordered_rows, exog, list(exog.columns), codes, len(categories))
    model, fitted = _fit_ordered(codes, exog, link, options)
    names = [str(name) for name in fitted.params.index]
    # statsmodels names the cutpoints from the internal 0-based codes, which
    # would report a boundary against an outcome level the user never declared.
    # Relabel them with the declared levels while preserving their order.
    threshold_positions = range(len(exog.columns), len(names)) if fit_policy() >= 2 else [
        position for position, name in enumerate(names) if name not in exog.columns
    ]
    if len(threshold_positions) == len(threshold_labels):
        for label, position in zip(threshold_labels, threshold_positions, strict=True):
            names[position] = label
    versions = ctx.artifacts.get("_result_versions")
    reported = _at_cut_points(fitted, len(exog.columns)) if versions is None or versions.method_version == 2 else fitted
    coefficient_map = _fit_stats(reported, names)
    slope_names = [name for name in names if name in exog.columns]
    odds_ratios = (
        {
            name: {
                "odds_ratio": _exp_or_none(coefficient_map[name]["estimate"]),
                "ci_lower": _exp_or_none(coefficient_map[name]["ci_lower"]),
                "ci_upper": _exp_or_none(coefficient_map[name]["ci_upper"]),
            }
            for name in slope_names
        }
        if link == "logit"
        else None
    )
    probabilities = np.asarray(model.predict(fitted.params, exog=exog), dtype=float)
    parallel = _parallel_lines(codes, exog, categories, link=link)
    diagnostic = {
        "contract": "workbench.ordinal_logit.diagnostics.v1",
        "model_type": "ordinal_logit",
        "parallel_lines": parallel,
        "nobs": int(len(frame)),
        "validation": _validation_metadata("ordinal_logit"),
    }
    OrdinalDiagnosticsContract.from_dict(diagnostic)
    _persist_packet(env, "diagnostics_ordinal_logit_1", "model_results/diagnostics_ordinal_logit_1.json", diagnostic)
    primary = {
        "contract": "workbench.ordinal_logit.result.v1",
        "schema_version": 1,
        "model_id": "ordinal_logit_1",
        "model_type": "ordinal_logit",
        "engine": "statsmodels",
        "nobs": int(len(frame)),
        "outcome_levels": categories,
        "link": link,
        "coefficients": coefficient_map,
        "odds_ratios": odds_ratios,
        "predicted_probabilities": _ordinal_probability_rows(probabilities, categories),
        "marginal_effects": _marginal_probability_effects(model, fitted.params, exog, slope_names, categories),
        "diagnostic_artifacts": ["diagnostics_ordinal_logit_1"],
        "validation": _validation_metadata("ordinal_logit"),
    }
    if fit_policy() >= 2:
        primary.update(fit_policy_version=fit_policy(), llf=float(fitted.llf), llnull=float(fitted.llnull),
                       llr=float(fitted.llr), llr_pvalue=float(fitted.llr_pvalue), df_model=len(exog.columns),
                       aic=float(fitted.aic), bic=float(fitted.bic), pseudo_r2=float(fitted.prsquared))
    OrdinalResultContract.from_dict(primary)
    _record_kernel(ctx, reported, model_id="ordinal_logit_1", model_type="ordinal_logit", nobs=int(len(frame)), names=names)
    return "ordinal_logit_1", primary, None


def _parallel_lines(
    codes: np.ndarray,
    exog: pd.DataFrame,
    categories: list[str],
    *,
    link: str,
) -> dict[str, Any]:
    slopes: list[dict[str, Any]] = []
    model_class = sm.Logit if link == "logit" else sm.Probit
    design = sm.add_constant(exog, has_constant="add")
    require_unique_terms(design.columns)
    for threshold in range(1, len(categories)):
        binary = (codes >= threshold).astype(int)
        if len(np.unique(binary)) < 2:
            continue
        try:
            result = fit_at_optimum(
                model_class(binary, design), lambda model: model.fit(disp=False))
            slopes.append({"threshold": threshold, "coefficients": {str(name): _json_safe(value) for name, value in zip(result.params.index, result.params)}})
        except Exception:
            continue
    if len(slopes) < 2:
        return {"status": "insufficient_support", "method": f"cumulative_{link}_slope_range", "comparisons": slopes}
    names = list(exog.columns)
    ranges = {name: _json_safe(max(float(row["coefficients"].get(name, np.nan)) for row in slopes) - min(float(row["coefficients"].get(name, np.nan)) for row in slopes)) for name in names}
    return {"status": "computed", "method": f"cumulative_{link}_slope_range", "slope_ranges": ranges, "comparisons": slopes}


def _additive_design(exog, absorbed="the intercept absorbs any constant"):
    if fit_policy() < 7:
        return exog, {}
    origins = linear_origins(exog, exog.columns, condition=True)
    design = relative_frame(exog, origins).astype(float)
    _check_slopes(design, absorbed)
    return design, origins


def _record_origins(result, origins):
    if fit_policy() >= 7:
        result.update(fit_policy_version=fit_policy(), linear_origins={k: str(v) for k, v in origins.items()})


def _nominal_inference(fitted, origins):
    if not origins:
        return fitted
    core = fitted._results
    public = copy(core)
    offsets = [origins.get(term, 0) for term in core.model.exog_names]
    parameters = [linear_parameters(column, offsets, 0) for column in core.params.T]
    public.params = np.column_stack([row[0] for row in parameters])
    transform = np.kron(np.eye(len(parameters)), parameters[0][1])
    public.normalized_cov_params = linear_covariance(transform, core.normalized_cov_params, origins)
    public.cov_params_default = linear_covariance(transform, core.cov_params(), origins)
    public._cache = {"llf": fitted.llf}
    return type(fitted)(public)


def fit_multinomial(ctx: Any, env: Any) -> tuple[str, dict[str, Any], Any]:
    from statsmodels.discrete.discrete_model import MNLogit

    frame, target, exog_raw, _ = _frame(ctx, ctx.artifacts["_normalized_y"], ctx.artifacts["_normalized_x"])
    labels = target.astype(str)
    outcome_levels = sorted(labels.unique().tolist())
    if len(outcome_levels) < 3:
        raise ValueError("MULTINOMIAL_OUTCOME_REQUIRES_AT_LEAST_THREE_LEVELS")
    options = dict(ctx.artifacts.get("_model_options") or {})
    requested_base = options.get("base_category")
    base_category = str(requested_base) if requested_base is not None else outcome_levels[-1]
    if base_category not in outcome_levels:
        raise ModelOptionsValidationError(
            "MULTINOMIAL_BASE_CATEGORY_UNKNOWN",
            f"base_category must match an observed outcome level: {base_category}",
            {"base_category": base_category, "outcome_levels": outcome_levels},
        )
    # statsmodels' MNLogit uses the first coded level as the reference category.
    # Keep the public outcome order stable, but put the declared reference first
    # in the private coding order so coefficient labels and probabilities agree.
    model_categories = [base_category] + [category for category in outcome_levels if category != base_category]
    category_codes = pd.Categorical(labels, categories=model_categories, ordered=False).codes
    del labels
    exog_raw, origins = _additive_design(exog_raw)
    exog = sm.add_constant(exog_raw, has_constant="add")
    require_unique_terms(exog.columns)
    require_unique_terms(f"{category}:{name}" for category in model_categories[1:] for name in exog.columns)
    refuse_separated("The multinomial model", nominal_rows, exog, list(exog.columns), category_codes, len(model_categories))
    stable = checked_likelihood(
        MNLogit(category_codes, exog), lambda model: model.fit(disp=False, maxiter=int(options.get("maxiter", 500))),
        list(exog_raw.columns))
    fitted = _nominal_inference(stable, origins)
    params = np.asarray(fitted.params, dtype=float)
    standard_errors = np.asarray(fitted.bse, dtype=float)
    p_values = np.asarray(fitted.pvalues, dtype=float)
    confidence_intervals = np.asarray(fitted.conf_int(), dtype=float)
    names = [str(name) for name in exog.columns]
    non_base = model_categories[1:]
    coefficients: dict[str, Any] = {}
    rrr: dict[str, Any] = {}
    for category_index, category in enumerate(non_base):
        for term_index, name in enumerate(names):
            estimate = float(params[term_index, category_index])
            if confidence_intervals.ndim == 3:
                ci_lower = float(confidence_intervals[category_index, term_index, 0])
                ci_upper = float(confidence_intervals[category_index, term_index, 1])
            elif confidence_intervals.ndim == 2 and confidence_intervals.shape[0] == len(non_base) * len(names):
                interval_index = category_index * len(names) + term_index
                ci_lower = float(confidence_intervals[interval_index, 0])
                ci_upper = float(confidence_intervals[interval_index, 1])
            else:
                standard_error = float(standard_errors[term_index, category_index])
                ci_lower = estimate - 1.959963984540054 * standard_error
                ci_upper = estimate + 1.959963984540054 * standard_error
            key = f"{category}:{name}"
            coefficients[key] = {
                "estimate": _json_safe(estimate),
                "std_error": _json_safe(standard_errors[term_index, category_index]),
                "p_value": _json_safe(p_values[term_index, category_index]),
                "ci_lower": _json_safe(ci_lower),
                "ci_upper": _json_safe(ci_upper),
            }
            if origins and term_index == 0:
                coefficients[key]["centered_intercept"] = float(stable._results.params[0, category_index])
            retain_tail(coefficients[key])
            rrr[key] = {
                "relative_risk_ratio": _exp_or_none(estimate),
                "ci_lower": _exp_or_none(ci_lower),
                "ci_upper": _exp_or_none(ci_upper),
            }
            if fit_policy() >= 7 and None in rrr[key].values():
                rrr[key]["unavailable_reason"] = (
                    f"Exponentiating {key} exceeds numeric precision. Read the log coefficient or rebase the predictors.")
    probabilities = _probability_columns(np.asarray(stable.predict(exog), dtype=float), model_categories)
    margeff = stable.get_margeff(at="overall").summary_frame()
    marginal_effects = _json_safe(margeff.reset_index().to_dict(orient="records"))
    primary = {
        "contract": "workbench.multinomial_logit.result.v1",
        "schema_version": 1,
        "model_id": "multinomial_logit_1",
        "model_type": "multinomial_logit",
        "engine": "statsmodels",
        "nobs": int(len(frame)),
        "outcome_levels": outcome_levels,
        "base_category": base_category,
        "coefficients": coefficients,
        "relative_risk_ratios": rrr,
        "predicted_probabilities": {category: _json_safe(probabilities[category]) for category in outcome_levels},
        "marginal_effects": marginal_effects,
        "diagnostic_artifacts": ["diagnostics_multinomial_logit_1"],
        "validation": _validation_metadata("multinomial_logit"),
    }
    _record_origins(primary, origins)
    MultinomialResultContract.from_dict(primary)
    _persist_packet(
        env,
        "diagnostics_multinomial_logit_1",
        "model_results/diagnostics_multinomial_logit_1.json",
        {
            "contract": "workbench.multinomial_logit.diagnostics.v1",
            "model_type": "multinomial_logit",
            "outcome_levels": outcome_levels,
            "base_category": base_category,
            "nobs": int(len(frame)),
            "validation": _validation_metadata("multinomial_logit"),
        },
    )
    _record_kernel(
        ctx, fitted, model_id="multinomial_logit_1", model_type="multinomial_logit", nobs=int(len(frame)),
        names=[f"{category}:{name}" for category in non_base for name in names],
    )
    return "multinomial_logit_1", primary, None


def _at_risk_counts(points: np.ndarray, duration: np.ndarray, entry: np.ndarray | None) -> np.ndarray:
    """How many rows are at risk at each time, from sorted times rather than a scan of every row per time.

    Entry precedes duration (validated by fit_survival), so whoever ended before a time had entered by it.
    """
    ended_before = np.searchsorted(np.sort(duration), points, side="left")
    if entry is None:
        return len(duration) - ended_before
    return np.searchsorted(np.sort(entry), points, side="left" if fit_policy() >= 6 else "right") - ended_before


def _survival_curve(
    time: np.ndarray,
    status: np.ndarray,
    group: np.ndarray | None = None,
    entry: np.ndarray | None = None,
    group_levels: np.ndarray | None = None,
) -> list[dict[str, Any]]:
    from statsmodels.duration.survfunc import SurvfuncRight

    if group is None:
        groups = [("all", slice(None))]
    else:
        levels = np.unique(group) if group_levels is None else group_levels
        if len(levels) > np.dtype(np.intp).itemsize and (
            group.dtype.kind in "fiubUS" or pd.api.types.infer_dtype(group, skipna=False) == "string"
        ) and not pd.isna(levels).any():
            positions, offsets = group_slices(np.searchsorted(levels, group), len(levels))
            groups = ((str(value), positions[offsets[i]:offsets[i + 1]]) for i, value in enumerate(levels))
        else:
            groups = ((str(value), group == value) for value in levels)
    curves: list[dict[str, Any]] = []
    for label, rows in groups:
        group_entry = entry[rows] if entry is not None else None
        group_time = time[rows]
        curve = SurvfuncRight(group_time, status[rows], entry=group_entry)
        points = np.asarray(curve.surv_times)
        curves.extend(native_io.column_records({
            "group": label, "time": points, "survival": np.asarray(curve.surv_prob),
            "n_at_risk": _at_risk_counts(points, group_time, group_entry),
        }, null_nonfinite=True))
    return curves


def _survival_clock(frame: pd.DataFrame, name: str) -> np.ndarray:
    from ....data_v2 import holds_wide_integer

    values = pd.to_numeric(frame[name], errors="raise")
    if fit_policy() >= 6 and holds_wide_integer(values):
        raise ValueError(f"SURVIVAL_TIME_PRECISION: Rebase {name} and the other time columns to a common origin before fitting.")
    return values.to_numpy(dtype=float)


def fit_survival(ctx: Any, env: Any) -> tuple[str, dict[str, Any], Any]:
    from statsmodels.duration.survfunc import survdiff
    from ....native_cox import FastPHReg

    options = dict(ctx.artifacts.get("_model_options") or {})
    validate_survival_options(options)
    event_column = str(options["event_column"])
    extra_columns = [event_column]
    if options.get("group_column"):
        extra_columns.append(str(options["group_column"]))
    if options.get("entry_column"):
        extra_columns.append(str(options["entry_column"]))
    frame, _target, exog, keep = _frame(ctx, ctx.artifacts["_normalized_y"], ctx.artifacts["_normalized_x"], extra_columns)
    duration_name = ctx.artifacts["_normalized_y"]
    duration = _survival_clock(frame, duration_name)
    raw_status = pd.to_numeric(frame[event_column], errors="raise").to_numpy(dtype=float)
    if not np.isfinite(duration).all() or (duration <= 0).any():
        raise ValueError(f"SURVIVAL_DURATION_MUST_BE_FINITE_AND_POSITIVE: Check {duration_name} for invalid times.")
    if not np.isfinite(raw_status).all() or not np.isin(raw_status, [0, 1]).all() or not raw_status.any():
        raise ValueError(f"SURVIVAL_EVENT_COLUMN_MUST_BE_BINARY_WITH_AN_EVENT: Code {event_column} as 0 or 1 with at least one event.")
    status = raw_status.astype(int)
    group = None
    group_column = options.get("group_column")
    if group_column:
        if str(group_column) not in frame.columns:
            raise ValueError(f"SURVIVAL_GROUP_COLUMN_MISSING: {group_column}")
        group = frame[str(group_column)].to_numpy()
    entry = None
    if options.get("entry_column"):
        entry = _survival_clock(frame, str(options["entry_column"]))
        if (
            not np.isfinite(entry).all()
            or (entry < 0).any()
            or (entry >= duration).any()
        ):
            raise ValueError(
                f"SURVIVAL_ENTRY_MUST_BE_FINITE_NONNEGATIVE_AND_BEFORE_DURATION: "
                f"Use finite {options['entry_column']} values at or above zero and strictly before {duration_name}.")
    fit_entry = entry
    if entry is not None and fit_policy() >= 6:
        exits = np.unique(duration)
        fit_entry = exits[np.searchsorted(exits, entry, side="right")]
    ties = str(options.get("ties", "breslow"))

    def cox(design: Any) -> Any:
        return FastPHReg(duration, design, status=status, entry=fit_entry, ties=ties)

    exog, origins = _additive_design(exog, "the baseline hazard absorbs any constant")
    names = [str(name) for name in exog.columns]
    if fit_policy() >= 7:
        require_risk_overlap(exog, names, duration, status, entry)
    fitted = checked_likelihood(cox(exog), lambda model: model.fit(), names, lambda _, design: cox(design))
    coefficient_map = _fit_stats(fitted, names)
    for name, values in coefficient_map.items():
        values["hazard_ratio"] = _exp_or_none(values["estimate"])
        if fit_policy() >= 7 and values["hazard_ratio"] is None:
            values["hazard_ratio_unavailable_reason"] = (
                f"Exponentiating {name} exceeds numeric precision. Read the log coefficient or rescale {name}.")
    event_mask = status == 1
    event_axis = duration[event_mask]
    event_times, event_counts = np.unique(event_axis, return_counts=True)
    censored_sorted = np.sort(duration[~event_mask])
    risk_set = native_io.column_records({
        "time": event_times, "at_risk": _at_risk_counts(event_times, duration, entry),
        "events": event_counts,
        "censored": np.searchsorted(censored_sorted, event_times, "right") - np.searchsorted(censored_sorted, event_times, "left"),
    })
    log_rank: dict[str, Any] = {"status": "not_requested"}
    group_levels = None
    if group is not None:
        group_levels = np.unique(group)
        if len(group_levels) == 2:
            try:
                chisq, pvalue = survdiff(duration, status, group, entry=entry)
            except np.linalg.LinAlgError:
                if fit_policy() < 6:
                    raise
                log_rank = {"status": "unavailable", "reason": f"Check {group_column} for overlap at event times."}
            else:
                if fit_policy() >= 7:
                    pvalue = stats.chi2.sf(chisq, len(group_levels)-1)
                log_rank = {"status": "computed", "statistic": _json_safe(chisq), "p_value": _json_safe(pvalue), "groups": [str(value) for value in group_levels]}
                if fit_policy() >= 7:
                    retain_tail(log_rank, statistic=math.sqrt(chisq))
        elif fit_policy() >= 6:
            log_rank = {"status": "unavailable", "reason": f"Choose two groups in {group_column} or run a separate log-rank test."}
    if fit_policy() >= 6 and ties == "efron" and np.any(event_counts > 1):
        from ..survival_analysis.ph_diagnostics import efron_residuals

        residuals = efron_residuals(fitted, duration, entry, event_mask, event_times, event_counts)
    else:
        residuals = np.asarray(getattr(fitted, "schoenfeld_residuals", np.empty((0, len(names)))), dtype=float)
    schoenfeld: list[dict[str, Any]] = []
    for index, name in enumerate(names):
        if residuals.ndim == 2 and residuals.shape[1] > index:
            values = (
                residuals[event_mask, index]
                if residuals.shape[0] == len(duration)
                else residuals[:, index]
            )
        else:
            values = np.array([])
        finite = np.isfinite(values) & np.isfinite(event_axis[: len(values)])
        finite_values = values[finite]
        finite_times = event_axis[: len(values)][finite]
        corr = stats.pearsonr(finite_times, finite_values)[0] if len(finite_values) > 2 and np.std(finite_values) > 0 else np.nan
        schoenfeld.append({"variable": name, "residuals": _json_safe(values), "time_correlation": _json_safe(corr), "status": "computed" if len(finite_values) > 2 else "insufficient_support"})
    evidence = {
        "contract": "workbench.survival.v1",
        "model_type": "survival_cox",
        "duration_column": ctx.artifacts["_normalized_y"],
        "event_column": event_column,
        "entry_column": str(options["entry_column"]) if options.get("entry_column") else None,
        "nobs": int(len(frame)),
        "censoring": {"events": int(status.sum()), "censored": int((status == 0).sum())},
        "time_to_event": {
            "duration_column": ctx.artifacts["_normalized_y"],
            "event_column": event_column,
            "entry_column": str(options["entry_column"]) if options.get("entry_column") else None,
        },
        "kaplan_meier": _survival_curve(duration, status, group, entry, group_levels),
        "log_rank": log_rank,
        "risk_set": risk_set,
        "schoenfeld": schoenfeld,
        "validation": _validation_metadata("survival_cox"),
    }
    SurvivalEvidenceContract.from_dict(evidence)
    # The curve, log-rank, and residuals are already normalized where built.
    _persist_packet(env, "survival_evidence", "survival/evidence.json", evidence,
                    artifact_type="survival_evidence", normalize_json=False)
    primary = {
        "schema_version": 1,
        "model_id": "survival_cox_1",
        "model_type": "survival_cox",
        "engine": "statsmodels",
        "nobs": int(len(frame)),
        "coefficients": coefficient_map,
        "hazard_ratios": {name: values.get("hazard_ratio") for name, values in coefficient_map.items()},
        "survival_evidence_artifact": "survival_evidence",
    }
    if fit_policy() >= 6:
        primary.update(fit_policy_version=fit_policy(), ties=ties)
    _record_origins(primary, origins)
    from ..survival_analysis.ph_diagnostics import ph_score_test
    from ...completion_evidence import publish_completion_evidence
    from ....services.completion_products import array_fingerprint
    design = exog.to_numpy(dtype=float)
    ph = ph_score_test(duration, status, design, fitted.params,
                       names, ties=str(options.get('ties', 'breslow')), entry=entry)
    publish_completion_evidence(ctx, env, primary,
        point_definition={'family': 'survival_cox', 'names': names, 'time': array_fingerprint(duration),
                          'event': array_fingerprint(status), 'design': array_fingerprint(design),
                          'entry': None if entry is None else array_fingerprint(entry),
                          'ties': options.get('ties', 'breslow')},
        retained_positions=np.flatnonzero(keep), diagnostics={'proportional_hazards': ph},
        diagnostic_artifact_ids=['survival_evidence'])
    _record_kernel(ctx, fitted, model_id="survival_cox_1", model_type="survival_cox", nobs=int(len(frame)), names=names)
    return "survival_cox_1", primary, None


def _fit_one_quantile(target: np.ndarray, exog: pd.DataFrame, quantile: float) -> Any:
    """One quantile fit, redone on rescaled columns when a column's size kept it from the optimum.

    At the optimum the rows off the fitted plane pull each column by no more than the rows on it can
    hold: their number times the larger tail share times the column's largest value, whatever the units.
    """
    from statsmodels.regression.quantile_regression import QuantReg

    model = QuantReg(target, exog)
    fitted = model.fit(q=quantile, max_iter=QUANTILE_ITERATIONS)
    if version_in_force() == LOSSY:
        return fitted
    scales = column_scales(exog)
    residual = np.asarray(fitted.resid)
    on_plane = np.abs(residual) <= 1e-5 * np.abs(target).max()
    design = exog.to_numpy(dtype=float) / np.abs(exog.to_numpy(dtype=float)).max(axis=0, initial=np.finfo(float).tiny)
    pull = np.abs(design.T @ np.where(on_plane, 0.0, quantile - (residual < 0)))
    optimal = np.all(pull <= max(quantile, 1 - quantile) * np.count_nonzero(on_plane) + 1e-6)
    unfinished = fitted.iterations >= QUANTILE_ITERATIONS and far_from_one(scales)
    if (scales == 1).all() or optimal and not unfinished:
        return fitted
    return in_original_units(QuantReg(target, exog / scales).fit(q=quantile, max_iter=QUANTILE_ITERATIONS), model, scales)


def fit_quantile(ctx: Any, env: Any) -> tuple[str, dict[str, Any], Any]:
    frame, target, exog_raw, _ = _frame(ctx, ctx.artifacts["_normalized_y"], ctx.artifacts["_normalized_x"])
    options = dict(ctx.artifacts.get("_model_options") or {})
    quantiles = sorted(float(q) for q in options.get("quantiles", [0.25, 0.5, 0.75]))
    path = None
    if fit_policy() >= 7:
        from ....econometrics.quantile_path import QuantilePath

        exog_raw, origins = _additive_design(exog_raw)
        response = pd.to_numeric(target, errors="raise").to_frame()
        outcome = linear_origins(response, response.columns, condition=True)
        target = relative_frame(response, outcome)[target.name]
        origins.update(outcome)
    exog = sm.add_constant(exog_raw, has_constant="add")
    require_unique_terms(exog.columns)
    if fit_policy() >= 7:
        path = QuantilePath(target, exog, origins)
    fits: dict[str, Any] = {}
    confidence_intervals: dict[str, Any] = {}
    fitted_by_q: dict[float, Any] = {}
    names = [str(name) for name in exog.columns]
    for quantile in quantiles:
        fitted = path.solve(quantile) if path else _fit_one_quantile(target.to_numpy(dtype=float), exog, quantile)
        fitted_by_q[quantile] = fitted
        fits[str(quantile)] = {"quantile": quantile, "coefficients": _fit_stats(fitted, names)}
        if path:
            fits[str(quantile)].update(fitted.metadata())
            if origins:
                fits[str(quantile)]["coefficients"][names[0]]["centered_intercept"] = float(fitted.relative[0])
            for name, row in fits[str(quantile)]["coefficients"].items():
                if interval_collapsed(row):
                    row["ci_lower"] = row["ci_upper"] = None
                    row["interval_unavailable_reason"] = (
                        f"The interval for {name} is too narrow to display. Rebase {target.name} and refit.")
        confidence_intervals[str(quantile)] = {
            name: [
                fits[str(quantile)]["coefficients"][name]["ci_lower"],
                fits[str(quantile)]["coefficients"][name]["ci_upper"],
            ]
            for name in names
        }
    bootstrap_reps = int(options.get("bootstrap_reps", 0))
    if path and bootstrap_reps == 1:
        raise ValueError("A bootstrap interval needs at least two resamples. Increase bootstrap_reps or use zero.")
    bootstrap: dict[str, Any] = {
        "repetitions": bootstrap_reps,
        "random_state": int(options.get("random_state", 0)),
        "successful_repetitions": {},
        "intervals": {},
    }
    adjacent = list(zip(quantiles, quantiles[1:]))
    paired = {pair: [] for pair in adjacent}
    if bootstrap_reps:
        rng = np.random.default_rng(int(options.get("random_state", 0)))
        estimates = {str(q): {name: [] for name in names} for q in quantiles}
        for repetition in range(bootstrap_reps):
            indices = rng.integers(0, len(target), len(target))
            if path:
                draw = path.draw(indices, repetition + 1)
                points = {q: path.solve(q, draw) for q in quantiles}
                for q, fitted in points.items():
                    for term, estimate in fitted.params.items():
                        estimates[str(q)][term].append(float(estimate))
                for pair in adjacent:
                    paired[pair].append(path.difference(points[pair[0]], points[pair[1]]))
                continue
            for quantile in quantiles:
                try:
                    fitted = _fit_one_quantile(target.to_numpy(dtype=float)[indices], exog.iloc[indices], quantile)
                    for index, name in enumerate(names):
                        estimates[str(quantile)][name].append(float(fitted.params.iloc[index]))
                except Exception:
                    continue
        for q_key, term_values in estimates.items():
            successful = min((len(values) for values in term_values.values()), default=0)
            bootstrap["successful_repetitions"][q_key] = successful
            bootstrap["intervals"][q_key] = {name: ([float(np.percentile(values, 2.5)), float(np.percentile(values, 97.5))] if values else [None, None]) for name, values in term_values.items()}
    else:
        bootstrap["successful_repetitions"] = {str(q): 0 for q in quantiles}
    comparisons: list[dict[str, Any]] = []
    for lower, upper in adjacent:
        lower_result = fitted_by_q[lower]
        upper_result = fitted_by_q[upper]
        if path:
            extras = fits[str(lower)]["comparison_to_next"] = {}
            for row, detail in path.compare(lower_result, upper_result, paired[lower, upper]):
                comparisons.append(row)
                extras[row["term"]] = detail
            continue
        for index, name in enumerate(names):
            difference = float(upper_result.params.iloc[index] - lower_result.params.iloc[index])
            se = float(np.sqrt(upper_result.bse.iloc[index] ** 2 + lower_result.bse.iloc[index] ** 2))
            z_value = difference / se if se > 0 else np.nan
            comparisons.append({"term": name, "lower_quantile": lower, "upper_quantile": upper, "difference": _json_safe(difference), "std_error": _json_safe(se), "p_value": _json_safe(2 * stats.norm.sf(abs(z_value))) if np.isfinite(z_value) else None})
    reference_quantile = min(quantiles, key=lambda q: abs(q - 0.5))
    median = fitted_by_q[reference_quantile]
    primary = {
        "contract": "workbench.quantile_regression.result.v1",
        "schema_version": 1,
        "model_id": "quantile_regression_1",
        "model_type": "quantile_regression",
        "engine": "scipy-highs" if path else "statsmodels",
        "nobs": int(len(frame)),
        "quantiles": quantiles,
        "fits": fits,
        "coefficients": fits[str(reference_quantile)]["coefficients"],
        "reference_quantile": reference_quantile,
        "confidence_intervals": confidence_intervals,
        "bootstrap": bootstrap,
        "cross_quantile_comparisons": comparisons,
        "validation": _validation_metadata("quantile_regression"),
    }
    if path:
        from ....contracts.model.inference_kernel import build_inference_kernel
        from ....contracts.model.quantile_regression import JOINT_COVARIANCE

        _record_origins(primary, origins)
        record_inference_kernel(ctx, build_inference_kernel(
            model_id=primary["model_id"], model_type=primary["model_type"], param_names=names,
            params=median.params, vcov=median.covariance(), nobs=len(frame), reference_distribution="z",
            df_resid=None, loglik=None, covariance_estimator=JOINT_COVARIANCE,
            unavailable={"coef_vcov": median.reason} if median.reason else None))
    QuantileRegressionResultContract.from_dict(primary)
    return "quantile_regression_1", primary, median


def model_handlers() -> dict[str, ModelHandler]:
    return {
        "ordinal_logit": ModelHandler("ordinal_logit", "ordinal_logit_1", ("ordinal",), fit_ordinal, validate_ordinal_options, _options_contract("ordinal_logit")),
        "multinomial_logit": ModelHandler("multinomial_logit", "multinomial_logit_1", ("nominal",), fit_multinomial, validate_multinomial_options, _options_contract("multinomial_logit")),
        "survival_cox": ModelHandler("survival_cox", "survival_cox_1", ("survival",), fit_survival, validate_survival_options, _options_contract("survival")),
        "quantile_regression": ModelHandler("quantile_regression", "quantile_regression_1", ("continuous",), fit_quantile, validate_quantile_options, _options_contract("quantile_regression")),
    }
