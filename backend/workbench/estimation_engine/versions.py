"""Dispatch a versioned model fit without altering the v1.9.1 numerical code."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from importlib import import_module
from math import sqrt
from typing import Any

from ..contracts.model.result_versions import LEGACY_FAST, POISSON_HC0_POLICY, V1, V2, VERSIONS_KEY, ResultVersionError, ResultVersions
from ..engine.context import ModelingContext
from ..engine.registry import HandlerFn, ModelHandler, ModelOptionsValidationError
from . import FAST, REFERENCE, stored_choice


def v2_fit_for(family: str, ctx: ModelingContext) -> HandlerFn | None:
    """RE owns request-specific admission and the complete product fit."""
    try:
        implementation = import_module("workbench.estimation_v2")
    except ModuleNotFoundError as error:
        if error.name != "workbench.estimation_v2":
            raise
        return None
    resolver = getattr(implementation, "FITTER_RESOLVERS", {}).get(family)
    if resolver is not None:
        return resolver(ctx)
    # These families require a resolver for the covariance and study design.
    if family in ("iv_2sls", "poisson"):
        return None
    return getattr(implementation, "FITTERS", {}).get(family)


def select_handler(handler: ModelHandler, family: str, requested: str,
                   ctx: ModelingContext) -> tuple[ModelHandler, ResultVersions]:
    if requested == FAST:
        if family != "iv_2sls":
            return handler, ResultVersions(LEGACY_FAST, V1, fallback_reason="The legacy fast engine covers IV 2SLS only.")
        return handler, ResultVersions(LEGACY_FAST, LEGACY_FAST)
    if requested == V1:
        return handler, ResultVersions(V1, V1)
    fit = v2_fit_for(family, ctx)
    if fit is not None:
        return replace(handler, fit=fit), ResultVersions(V2, V2)
    reason = f"Numerical engine v2 is not implemented for {family}."
    evidence = {"model_type": family, "requested_engine_version": V2}
    if family in ("iv_2sls", "poisson"):
        covariance = ctx.artifacts.get("_covariance") or ("robust" if family == "iv_2sls" else "unspecified")
        reason = f"No complete numerical engine v2 fit is available for {family} with covariance {covariance!r}."
        evidence["covariance"] = covariance
    if requested == V2:
        raise ModelOptionsValidationError("ENGINE_VERSION_UNAVAILABLE", reason, evidence)
    return handler, ResultVersions(V2, V1, fallback_reason=reason)


def versions_after_fit(versions: ResultVersions, result: Mapping[str, Any], *, family: str,
                       covariance: str | None, kernel: Mapping[str, Any] | None) -> ResultVersions:
    if versions.used == V2 and family == "poisson":
        robust = covariance == "robust"
        estimator = "HC0" if robust else "nonrobust"
        if (covariance not in ("robust", "unadjusted") or not kernel
                or (kernel.get("model_id"), kernel.get("model_type"), kernel.get("vcov_scope"),
                    kernel.get("reference_distribution"), kernel.get("covariance_estimator"))
                != ("poisson_1", "poisson", "full", "z", estimator)
                or (not robust and result.get("covariance_estimator") not in (None, "nonrobust"))):
            raise ModelOptionsValidationError("INFERENCE_POLICY_EVIDENCE_MISMATCH",
                                              "Poisson inference kernel disagrees with the requested covariance.")
        if robust:
            # record_inference_kernel validated the dimensions. Require the
            # same estimates and standard errors in the human-facing packet.
            terms = result.get("coefficients")
            names = kernel["param_names"]
            if (not isinstance(terms, Mapping) or set(terms) != set(names)
                    or kernel["vcov_param_names"] != names or "coef_vcov" not in kernel["interfaces"]
                    or any(not isinstance(terms[name], Mapping)
                           or terms[name].get("estimate") != kernel["params"][i]
                           or kernel["vcov"][i][i] < 0
                           or terms[name].get("std_error") != sqrt(kernel["vcov"][i][i])
                           for i, name in enumerate(names))):
                raise ModelOptionsValidationError("INFERENCE_POLICY_EVIDENCE_MISMATCH",
                                                  "Poisson coefficients or standard errors disagree with its HC0 kernel.")
            selection = replace(versions, policy=POISSON_HC0_POLICY)
            try:
                return ResultVersions.for_result(selection.as_dict(), result)
            except ResultVersionError as error:
                raise ModelOptionsValidationError(error.code, str(error)) from error
    if versions.used != LEGACY_FAST:
        return versions
    selection = result.get("engine_selection") or {}
    if selection.get("used") == REFERENCE:
        return replace(versions, used=V1, fallback_reason=selection["reason"])
    return versions


def rerun_choice(inputs: Mapping[str, Any], from_node: str | None) -> str:
    """An unversioned source predates v2. A versioned source pins what ran."""
    receipts = inputs.get(VERSIONS_KEY)
    if receipts is None:
        choice = stored_choice((inputs.get("form") or {}).get("estimation_engine"))
        return choice or V1
    model_id = from_node.removeprefix("model:") if from_node else None
    if not isinstance(receipts, Mapping) or model_id not in receipts:
        raise ResultVersionError("RESULT_VERSIONS_INVALID", "No saved version for the selected model node.")
    versions = ResultVersions.from_dict(receipts[model_id], model_id=model_id)
    if versions.policy == POISSON_HC0_POLICY and (inputs.get("form") or {}).get("covariance") != "robust":
        raise ResultVersionError("INFERENCE_POLICY_EVIDENCE_MISMATCH", "Saved Poisson HC0 requires robust covariance.")
    return FAST if versions.used == LEGACY_FAST else versions.used
