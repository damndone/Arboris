"""Dispatch a versioned model fit without altering the v1.9.1 numerical code."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from importlib import import_module
from typing import Any

from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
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
    contract = MODEL_FAMILY_CONTRACTS.get(family)
    if contract and contract.v2_resolver_default_covariance is not None:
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
    contract = MODEL_FAMILY_CONTRACTS.get(family)
    if contract and contract.v2_resolver_default_covariance is not None:
        covariance = ctx.artifacts.get("_covariance") or contract.v2_resolver_default_covariance
        reason = f"No complete numerical engine v2 fit is available for {family} with covariance {covariance!r}."
        evidence["covariance"] = covariance
    if requested == V2:
        raise ModelOptionsValidationError("ENGINE_VERSION_UNAVAILABLE", reason, evidence)
    return handler, ResultVersions(V2, V1, fallback_reason=reason)


def versions_after_fit(versions: ResultVersions, result: Mapping[str, Any], *, family: str,
                       covariance: str | None, kernel: Mapping[str, Any] | None) -> ResultVersions:
    contract = MODEL_FAMILY_CONTRACTS.get(family)
    if versions.used == V2 and contract and contract.v2_result_versions:
        try:
            return contract.v2_result_versions(versions, result, covariance, kernel)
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
