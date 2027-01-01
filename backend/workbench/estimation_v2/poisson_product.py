"""Product adapter for explicitly pinned independent-count Poisson."""
import ctypes
from dataclasses import dataclass

import numpy as np
from scipy.stats import norm

from ..contracts.model.family import model_family_contract
from ..contracts.model.inference_kernel import build_inference_kernel
from . import independent_numeric_fit
from ..econometrics.normalize import normalize_statsmodels_result
from ..engine.inference_kernels import record_inference_kernel
from ..postestimation.margins import marginal_effects
from ..postestimation.parquet_sample import sample_fingerprint as _sample_fingerprint
from ._native import library
from .linear import _prepare_frame, check_covariance_version, hc_covariance
from .poisson import _fit_arrays


POISSON = model_family_contract("poisson")


def resolve_poisson(ctx):
    a = ctx.artifacts
    if (ctx.requested_model_type != POISSON.family or a.get("_covariance") not in ("unadjusted", "robust")
            or not independent_numeric_fit(ctx, a.get("_poisson_x"))):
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


def fit_poisson(ctx, env, *, covariance_version=1):
    frame = ctx.data.frame
    a = ctx.artifacts
    names, rows, y, x, _ = _prepare_frame(frame, a["_normalized_y"], a["_poisson_x"])
    if len(y) <= len(names):
        raise ValueError("Poisson inference needs positive residual degrees of freedom")
    env.checkpoint()
    check_covariance_version(covariance_version)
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
        covariance = hc_covariance(x, residuals, inverse_bread, "HC0", covariance_version, weights=mu)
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
