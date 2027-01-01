"""Versioned numerical kernels. Only fully admitted product families enter FITTERS."""

FITTERS = {}


def independent_numeric_fit(ctx, predictors):
    from ..contracts.model.inference_kernel import MAX_FULL_VCOV_PARAMS
    from ..estimation_engine import independent_design

    return (bool(predictors) and len(predictors) < MAX_FULL_VCOV_PARAMS and not ctx.exposure_col
            and not set(predictors).intersection(ctx.artifacts.get("_categorical_vars") or ())
            and independent_design(ctx.artifacts))


def _covariance_version(ctx):
    """1 or absent replays released robust covariances; any value other than 1 or 2 is refused."""
    from .linear import check_covariance_version

    version = ctx.artifacts.get("_covariance_version", 1)
    check_covariance_version(version)
    return version


def _poisson_fit_for(ctx):
    if ctx.artifacts.get("_estimation_engine") != "v2":
        return None
    from functools import partial
    from .poisson_product import resolve_poisson

    version = _covariance_version(ctx)
    fit = resolve_poisson(ctx)
    return fit if fit is None or version == 1 else partial(fit, covariance_version=version)


def _ols_fit_for(ctx):
    a = ctx.artifacts
    if a.get("_estimation_engine") != "v2":
        return None
    from functools import partial
    from ..contracts.model.family import model_family_contract
    from ..engine.registry import MODEL_REGISTRY
    from .linear import fit_robust_ols

    version = _covariance_version(ctx)
    family = model_family_contract("ols")
    if (ctx.requested_model_type != family.family or a.get("_covariance") not in family.opt_in_v2_covariances
            or not independent_numeric_fit(ctx, a.get("_normalized_x"))):
        return None
    fit = fit_robust_ols if version == 1 else partial(fit_robust_ols, covariance_version=version)
    return partial(MODEL_REGISTRY[family.family].fit, native_fit=fit)


FITTER_RESOLVERS = {"poisson": _poisson_fit_for, "ols": _ols_fit_for}
