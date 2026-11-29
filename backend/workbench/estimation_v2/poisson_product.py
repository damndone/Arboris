"""Product adapter for explicitly pinned independent-count Poisson."""
import ctypes
import hashlib
import json
from dataclasses import dataclass

import numpy as np
from scipy.stats import norm

from ..contracts.model.family import model_family_contract
from ..contracts.model.inference_kernel import (
    MAX_FULL_VCOV_PARAMS, build_inference_kernel,
)
from ..econometrics.normalize import normalize_statsmodels_result
from ..engine.inference_kernels import record_inference_kernel
from ..postestimation.margins import marginal_effects
from ._native import library
from .linear import _prepare_frame
from .poisson import _fit_arrays


POISSON = model_family_contract("poisson")


def resolve_poisson(ctx):
    a = ctx.artifacts
    if (ctx.requested_model_type != POISSON.family or ctx.exposure_col
            or a.get("_covariance") not in ("unadjusted", "robust")):
        return None
    if any(a.get(key) for key in ("_by_group_request", "_imputation_request", "_frequency_weight",
                                   "_analysis_weight", "_sampling_weight", "_entity_col", "_time_col",
                                   "_model_options")) or any(
        value for key, value in a.items() if key.startswith("_survey_")
    ):
        return None
    predictors = a.get("_poisson_x") or []
    if (not predictors or len(predictors) + 1 > MAX_FULL_VCOV_PARAMS
            or set(predictors).intersection(a.get("_categorical_vars") or ())):
        return None
    return fit_poisson


@dataclass
class CountDesign:
    endog: np.ndarray
    exog: np.ndarray
    exog_names: tuple[str, ...]


@dataclass
class NativePoissonFit:
    """The fitted quantities consumed by the shared coefficient and diagnostics writers."""
    model: CountDesign
    params: np.ndarray
    bse: np.ndarray
    pvalues: np.ndarray
    fittedvalues: np.ndarray
    resid: np.ndarray
    llf: float
    prsquared: float
    deviance: float

    @property
    def nobs(self):
        return self.model.endog.size

    @property
    def df_resid(self):
        return self.nobs - self.params.size

    @property
    def aic(self):
        return 2 * (self.params.size - self.llf)

    @property
    def bic(self):
        return self.params.size * np.log(self.nobs) - 2 * self.llf

    def conf_int(self):
        radius = norm.ppf(.975) * self.bse
        return np.column_stack([self.params - radius, self.params + radius])

    def predict(self):
        return self.fittedvalues


def _sample_fingerprint(index, rows):
    # The inference-kernel contract hashes a compact JSON array of string
    # labels. Stream that same byte sequence without a sample-sized list.
    digest = hashlib.sha256(b"[")
    for start in range(0, len(rows), 1024):
        if start:
            digest.update(b",")
        labels = [str(label) for label in index.take(rows[start:start + 1024])]
        encoded = json.dumps(labels, ensure_ascii=False, separators=(",", ":"))
        digest.update(encoded[1:-1].encode("utf-8"))
    digest.update(b"]")
    return "rows-sha256:" + digest.hexdigest()


def fit_poisson(ctx, env):
    frame = ctx.data.frame
    a = ctx.artifacts
    names, rows, y, x, _ = _prepare_frame(frame, a["_normalized_y"], a["_poisson_x"])
    if len(y) <= len(names):
        raise ValueError("Poisson inference needs positive residual degrees of freedom")
    env.checkpoint()
    if a["_covariance"] not in ("robust", "unadjusted"):
        raise ValueError("Unsupported native Poisson covariance")
    inverse_bread = np.empty((len(names), len(names)))
    beta, _ = _fit_arrays(y, x, bread=inverse_bread)
    mu = np.empty_like(y)
    stats = np.empty(3)
    pointer = ctypes.POINTER(ctypes.c_double)
    status = library().arboris_poisson_fit_statistics(
        len(y), len(names), *(arr.ctypes.data_as(pointer) for arr in (y, x, beta, mu, stats)))
    if status:
        raise ArithmeticError("nonfinite Poisson likelihood or fitted means")
    ll, null_ll, deviance = map(float, stats)
    residuals = y - mu
    if a["_covariance"] == "robust":
        from ..inference import hc0_covariance_from_design

        covariance = hc0_covariance_from_design(x, residuals, inverse_bread)
        estimator = "HC0"
    else:
        covariance = inverse_bread
        estimator = "nonrobust"
    se = np.sqrt(np.diag(covariance))
    fitted = NativePoissonFit(CountDesign(y, x.T, names), beta, se, 2 * norm.sf(np.abs(beta / se)),
                              mu, residuals, ll, 1 - ll / null_ll, deviance)
    model_id = POISSON.expected_artifacts[0]
    kernel = build_inference_kernel(
        model_id=model_id, model_type=POISSON.family, param_names=names, params=beta, vcov=covariance,
        reference_distribution="z", df_resid=fitted.df_resid, df_method="asymptotic",
        loglik=ll, nobs=fitted.nobs, covariance_estimator=estimator,
        estimation_sample_fingerprint=_sample_fingerprint(frame.index, rows),
    )
    result = normalize_statsmodels_result(fitted, model_id, unit_irr=True)
    result.update(engine="arboris-estimation", model_type=POISSON.family)
    if estimator == "HC0":
        result["covariance_estimator"] = estimator
    effects = marginal_effects(kernel, dict(zip(names, x)), inverse_link="log", variables=names[1:])["effects"]
    result["marginal_effects"] = [
        {"term": e["variable"], "index": e["variable"], "dy/dx": e["estimate"], "Std. Err.": e["std_error"],
         "z": e["statistic"], "Pr(>|z|)": e["p_value"], "Conf. Int. Low": e["ci"][0], "Cont. Int. Hi.": e["ci"][1]}
        for e in effects
    ]
    result["marginal_effects_basis"] = "average_marginal_effect"
    record_inference_kernel(ctx, kernel)
    return model_id, result, fitted
