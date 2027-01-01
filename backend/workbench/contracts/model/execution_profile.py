"""Persisted request profiles projected from model-family declarations."""
from typing import Any, Mapping


def family_takes_covariance(model_type: str) -> bool:
    from .family import MODEL_FAMILY_CONTRACTS
    contract = MODEL_FAMILY_CONTRACTS.get(model_type)
    # Auto routing and unknown future requests retain their requested option.
    return True if contract is None else bool(contract.allows_covariance)


def require_cluster_binding(model_type, covariance):
    if covariance not in ("clustered", "one-way", "OneWayClusteredCovariance"):
        return
    from .family import MODEL_FAMILY_CONTRACTS
    contract = MODEL_FAMILY_CONTRACTS.get(model_type)
    if contract and contract.allows_covariance and not contract.supports_clustering:
        raise ValueError(f"{model_type} cannot bind a cluster column. Clustered inference is unavailable.")


def source_eligible_covariances(model_type: str) -> tuple[str, ...]:
    from .family import MODEL_FAMILY_CONTRACTS
    contract = MODEL_FAMILY_CONTRACTS.get(model_type)
    return contract.source_eligible_covariances if contract else ()


def new_analysis_covariance(model_type: str) -> str:
    """The covariance a new analysis gets when it names none; empty where nothing is written.

    `auto` gets the declared value too: it applies when the outcome leads to a
    family that takes it, and the other families ignore the covariance request.
    """
    from .family import MODEL_FAMILY_CONTRACTS
    if model_type == "auto":
        return next((c.new_analysis_covariance for c in MODEL_FAMILY_CONTRACTS.values() if c.new_analysis_covariance), "")
    contract = MODEL_FAMILY_CONTRACTS.get(model_type)
    return contract.new_analysis_covariance if contract else ""


def declares_fit_policy(operation: str) -> bool:
    from ..workflow.graph import WORKFLOW_STEP_SPEC_CONTRACTS
    from .result_versions import FIT_POLICY_KEY

    contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation)
    return bool(contract and FIT_POLICY_KEY in contract.field_schemas.get("options", {}).get("properties", {}))


def with_new_analysis_defaults(steps: list) -> list:
    """Pin the declared numerical policy before review without upgrading a saved plan."""
    from .result_versions import FIT_POLICY_KEY, record_fit_policy

    result = with_new_analysis_covariance(steps)
    for index, step in enumerate(result):
        if not isinstance(step, dict) or not isinstance(step.get("spec"), dict):
            continue
        operation = str(step.get("operation_id", ""))
        if not declares_fit_policy(operation):
            continue
        options = step["spec"].get("options", {})
        if isinstance(options, dict) and FIT_POLICY_KEY not in options:
            options = dict(options)
            record_fit_policy(options, new_analysis=True)
            result[index] = {**step, "spec": {**step["spec"], "options": options}}
    return result


def with_new_analysis_covariance(steps: list) -> list:
    """Write the family's default into each new model step that names no covariance.

    Written when a plan is composed, never when a saved one is read, so an earlier
    plan keeps the covariance it was reviewed with. A model that a likelihood-ratio
    step of the same plan reads keeps the model-based variance that test needs.
    """
    from .postestimation_steps import LIKELIHOOD_STEPS
    from ...run_request import has_sampling_design
    compared = {str(value).split(":")[1] for step in steps
                if isinstance(step, dict) and step.get("operation_id") in LIKELIHOOD_STEPS and isinstance(step.get("spec"), dict)
                for value in step["spec"].values() if str(value).startswith("step:")}
    result = []
    for step in steps:
        spec = step.get("spec") if isinstance(step, dict) and step.get("operation_id") == "model.genesis" else None
        if isinstance(spec, dict):
            branches = spec.get("branches")
            branches = branches if isinstance(branches, list) else []
            options = spec.get("model_options")
            named = (spec.get("covariance") is not None
                     or isinstance(options, dict) and options.get("covariance") is not None
                     or bool(branches) and all(isinstance(b, dict) and b.get("covariance") is not None for b in branches))
            default = new_analysis_covariance(str(spec.get("model_family") or ""))
            if (default and not named and not has_sampling_design(spec) and step.get("step_id") not in compared
                    and spec.get("estimation_engine") in (None, "", "v1")):
                step = {**step, "spec": {**spec, "covariance": default}}
        result.append(step)
    return result


def resolve_request_covariance(model_type: str, covariance: str, options: Mapping[str, Any]) -> str:
    from .family import MODEL_FAMILY_CONTRACTS
    contract = MODEL_FAMILY_CONTRACTS.get(model_type)
    if contract is None or contract.request_covariance is None:
        return covariance
    return contract.request_covariance(covariance, options)


def request_contract_summary(model_type: str, requested_covariance: str, *, entity_col, y, x) -> dict[str, Any]:
    from .family import MODEL_FAMILY_CONTRACTS
    contract = MODEL_FAMILY_CONTRACTS.get(model_type)
    applies = family_takes_covariance(model_type)
    return {
        "contract_version": contract.request_contract_version if contract else None,
        "model": model_type,
        "model_type": model_type,
        "covariance": (requested_covariance or "robust") if applies else None,
        "covariance_applies": applies,
        "covariance_explicit": bool(requested_covariance),
        "entity_col": entity_col,
        "y": y,
        "x": list(x),
        "source_eligible": requested_covariance in source_eligible_covariances(model_type),
    }


def ols_request_covariance(covariance, options):
    from .ols import effective_ols_covariance
    return effective_ols_covariance(covariance, options) if options else covariance


def panel_request_covariance(covariance, options):
    from .ols import effective_panel_covariance
    return effective_panel_covariance(covariance, options)[0]
