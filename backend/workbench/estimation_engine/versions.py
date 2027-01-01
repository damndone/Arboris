"""Dispatch a versioned model fit without altering the v1.9.1 numerical code."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from importlib import import_module
from typing import Any

from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
from ..contracts.model.result_versions import (
    FIT_POLICY_KEY, LEGACY_FAST, LEGACY_POLICY, PROJECTED_HC_POLICY, V1, V2, VERSIONS_KEY, ResultVersionError, ResultVersions,
)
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
    contract = MODEL_FAMILY_CONTRACTS.get(family)
    if contract and contract.v2_resolver_default_covariance is not None:
        return None
    return getattr(implementation, "FITTERS", {}).get(family)


def select_handler(handler: ModelHandler, family: str, requested: str,
                   ctx: ModelingContext) -> tuple[ModelHandler, ResultVersions]:
    if requested == FAST:
        contract = MODEL_FAMILY_CONTRACTS.get(family)
        if not contract or FAST not in contract.genesis_engines:
            return handler, ResultVersions(LEGACY_FAST, V1, fallback_reason="The legacy fast engine covers IV 2SLS only.")
        return handler, ResultVersions(LEGACY_FAST, LEGACY_FAST)
    if requested == V1:
        return handler, ResultVersions(V1, V1)
    fit = v2_fit_for(family, ctx)
    if fit is not None:
        projected = ctx.artifacts.get("_covariance_version") == 2
        return replace(handler, fit=fit), ResultVersions(V2, V2, PROJECTED_HC_POLICY if projected else LEGACY_POLICY)
    reason = f"Numerical engine v2 is not implemented for {family}."
    evidence = {"model_type": family, "requested_engine_version": V2}
    contract = MODEL_FAMILY_CONTRACTS.get(family)
    if contract and contract.opt_in_v2_covariances:
        reason = f"Numerical engine v2 for {family} requires an explicit, supported fit and covariance."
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
    if versions.policy != LEGACY_POLICY and (inputs.get("form") or {}).get("covariance") != "robust":
        raise ResultVersionError("INFERENCE_POLICY_EVIDENCE_MISMATCH", "The saved policy requires robust covariance.")
    return FAST if versions.used == LEGACY_FAST else versions.used


def pin_covariance(form, inputs, node, evidence):
    """Rerun a saved robust v2 fit with the covariance algorithm it recorded."""
    contract = MODEL_FAMILY_CONTRACTS.get(form.get("model_type"))
    key = node.removeprefix("model:") if node else None
    saved = (inputs or {}).get(VERSIONS_KEY, {}).get(key)
    if saved is None or not contract or not contract.projected_covariance:
        return
    versions = ResultVersions.from_dict(saved, model_id=key)
    if (versions.policy != PROJECTED_HC_POLICY and versions.used == form.get("estimation_engine") == V2
            and (inputs.get("form") or {}).get("covariance") == form.get("covariance") == "robust"):
        evidence.setdefault("rerun_inputs", {})["covariance_version"] = 1


def _rerun_pins(inputs):
    return {**(inputs.get("contract_metadata") or {}), **(inputs.get("rerun_inputs") or {})}


def covariance_version(family, covariance, root):
    from ..lineage.run_inputs import read_run_inputs

    contract = MODEL_FAMILY_CONTRACTS.get(family)
    if covariance != "robust" or not contract or not contract.projected_covariance:
        return 1
    inputs = read_run_inputs(root) if (root / "run_inputs.json").is_file() else {}
    return _rerun_pins(inputs).get("covariance_version", 2)


def pin_method(form, inputs, node, overrides, evidence):
    """Bind the requested upgrade or the original method before creating a child."""
    contract = MODEL_FAMILY_CONTRACTS.get(form.get("model_type"))
    form.pop("method_version", None)
    choice = overrides.get("method_version")
    if "method_version" in overrides and (not contract or type(choice) is not str
            or choice not in tuple(map(str, contract.method_versions[1:]))):
        raise ResultVersionError("METHOD_VERSION_UNAVAILABLE", "Select a supported method upgrade.")
    same = inputs is not None and (inputs.get("form") or {}).get("model_type", "auto") == form.get("model_type", "auto")
    key = node.removeprefix("model:") if node else None
    saved = inputs.get(VERSIONS_KEY, {}).get(key) if same else None
    previous = ResultVersions.from_dict(saved, model_id=key) if saved is not None else None
    if (previous and contract and contract.method_toggle and not overrides
            and (inputs.get("recorded_sensitivity") or {}).get("combined_metadata")):
        evidence.setdefault("rerun_inputs", {})["combined_method_metadata"] = True
    if contract and len(contract.method_versions) > 1:
        current = contract.default_method(form)
        if choice:
            form["method_version"] = int(choice)
        elif same and (contract.method_toggle not in overrides
                       or contract.default_method(inputs.get("form") or {}) == current):
            form["method_version"] = (previous.method_version if previous else None) or 1
        elif current != 1:
            form["method_version"] = current
    if previous and previous.requested != previous.used:
        source = inputs.get("form") or {}
        if overrides:
            version = source.get(FIT_POLICY_KEY, 1)
            if (type(version) is not int or version < 6
                    or {"estimation_engine","numerical_engine_version"}.intersection(overrides)):
                return
            if form.get("model_type", "auto") == "auto":
                if previous.requested == LEGACY_FAST:
                    form["estimation_engine"] = FAST
                else:
                    form.pop("estimation_engine", None)
                return
            method = form.get("method_version", 1)
            if source.get("covariance") != form.get("covariance") or method != (previous.method_version or 1):
                previous = replace(previous, method_version=method if method != 1 else None,
                                   fallback_reason="Kept the engine used by the source analysis. Select an engine to switch.")
        evidence.setdefault("rerun_inputs", {})["source_fit_versions"] = previous.as_dict()


def select_method(versions, family, root, *, artifacts=None):
    from ..lineage.run_inputs import read_run_inputs

    contract = MODEL_FAMILY_CONTRACTS.get(family)
    versioned = contract and len(contract.method_versions) > 1
    if not versioned and versions.requested != V1:
        return versions
    inputs = read_run_inputs(root) if (root / "run_inputs.json").is_file() else {}
    form = inputs.get("form") or {}
    version = form.get("method_version", contract.default_method(form)) if versioned else 1
    if versioned and (type(version) is not int or version not in contract.method_versions
                      or (version == 1 and "method_version" in form and not inputs.get("rerun_of"))):
        raise ModelOptionsValidationError("METHOD_VERSION_UNAVAILABLE", "Method version unavailable.", {"model_type": family})
    metadata = _rerun_pins(inputs)
    if artifacts is not None and contract and contract.method_toggle:
        artifacts["_combined_method_metadata"] = bool(inputs.get("rerun_of") and metadata.get("combined_method_metadata"))
    source = metadata.get("source_fit_versions")
    if source and inputs.get("rerun_of"):
        key = (inputs.get("from_node") or "").removeprefix("model:")
        original = ResultVersions.from_dict(source, model_id=contract.expected_artifacts[0] if versioned else key)
        if (original.used, original.policy, original.method_version or 1) != (versions.used, versions.policy, version):
            raise ModelOptionsValidationError("RESULT_VERSIONS_INVALID", "Pinned estimator changed on rerun.", {"model_type": family})
        return original
    return replace(versions, method_version=version if version != 1 else None)
