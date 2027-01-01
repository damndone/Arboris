"""Information criteria and the evidence needed to compare them."""
from __future__ import annotations

from collections.abc import Mapping
from math import isfinite, log


def penalized_likelihood(llf, n, k):
    return -2 * llf + 2 * k, -2 * llf + k * log(n)


def criteria_summary(model):
    if isinstance(model.get("criteria_unavailable"), str):
        return {"criteria_unavailable": str(model["criteria_unavailable"])[:320]}
    evidence = model.get("information_criteria")
    if not isinstance(evidence, Mapping) or evidence.get("basis") != "full_log_likelihood":
        return {}
    fields = ("nobs", "parameter_count", "estimated_ancillary")
    if (evidence.get("measure") not in ("binary", "count")
            or any(type(evidence.get(key)) is not int for key in fields)):
        return {}
    return {"information_criteria": {key: evidence[key] for key in ("basis", "measure", *fields)}}


def _identity(result):
    proof = result.get("information_criteria")
    if not isinstance(proof, Mapping) or proof.get("basis") != "full_log_likelihood":
        return None
    if proof.get("includes_response_constants") is not True or proof.get("measure") not in ("count", "binary"):
        return None
    if any(result.get(key) is not None for key in ("survey_design", "weights", "multiple_imputation")):
        return None
    n, k = proof.get("nobs"), proof.get("parameter_count")
    if type(n) is not int or type(k) is not int or n <= 0 or k <= 0 or n != result.get("nobs"):
        return None
    extra = proof.get("estimated_ancillary")
    if type(extra) is not int or extra < 0 or not isinstance(result.get("coefficients"), Mapping):
        return None
    if len(result["coefficients"]) + extra != k:
        return None
    llf = result.get("llf")
    if type(llf) not in (float, int) or not isfinite(llf):
        return None
    if (result.get("aic"), result.get("bic")) != penalized_likelihood(llf, n, k):
        return None
    identity = (result.get("y_column"), proof.get("measure"), proof.get("response_fingerprint"),
                proof.get("sample_fingerprint"))
    if not all(isinstance(item, str) and item for item in identity):
        return None
    return (*identity, n, result.get("fitted_source_rows"), result.get("fitted_row_mask"))


def criteria_comparison(models):
    if len(models) < 2 or not any("information_criteria" in m or "criteria_unavailable" in m for m in models):
        return {}
    identity = _identity(models[0])
    if identity is not None and all(_identity(m) == identity for m in models[1:]):
        return {"criteria_comparison": {"comparable": True, "basis": "full_log_likelihood"}}
    return {"criteria_comparison": {"comparable": False, "reason": (
        "Do not rank these fits by AIC or BIC. Refit with the same observations, response, "
        "weighting and verified likelihood convention.")}}
