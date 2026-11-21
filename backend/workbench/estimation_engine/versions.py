"""Dispatch a versioned model fit without altering the v1.9.1 numerical code."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from importlib import import_module
from typing import Any

from ..contracts.model.result_versions import LEGACY_FAST, V1, V2, VERSIONS_KEY, ResultVersionError, ResultVersions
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
    # IV adapters may support only selected covariance and diagnostic domains.
    if family == "iv_2sls":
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
    if family == "iv_2sls":
        covariance = ctx.artifacts.get("_covariance") or "robust"
        reason = f"No complete numerical engine v2 fit is available for {family} with covariance {covariance!r}."
        evidence["covariance"] = covariance
    if requested == V2:
        raise ModelOptionsValidationError("ENGINE_VERSION_UNAVAILABLE", reason, evidence)
    return handler, ResultVersions(V2, V1, fallback_reason=reason)


def versions_after_fit(versions: ResultVersions, result: Mapping[str, Any]) -> ResultVersions:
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
    versions = ResultVersions.from_dict(receipts[model_id])
    return FAST if versions.used == LEGACY_FAST else versions.used
