"""Outer proposal and authorization contract for composed workflows."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...contracts.common.errors import OperationValidationError
from ...refusals import refuse
from ..common import closed_object
from .contracts import HEAD_FIELDS, WORKFLOW_OPERATION_ID, WORKFLOW_OPERATION_VERSION, proposal_schema, reference_schema
from .registry import workflow_step_operations
from .graph import validate_workflow_steps

def single_model_spec(family, params, *, branch_id, fields, columns=None):
    """Project one model while keeping family options independent of covariance."""
    from ..model.ols import OLS_MODEL_TYPE
    from .validation import validate_model_genesis_spec

    branch = {"branch_id": branch_id, "outcome": params.get("y"), "predictors": list(params.get("x") or [])}
    spec = {"model_family": family.family, "branches": [branch]}
    spec.update((key, params[key]) for key in (*fields, "covariance") if key in params)
    options = params.get("model_options")
    if options is not None:
        if not isinstance(options, Mapping):
            raise refuse(OperationValidationError, "model.genesis model_options must be an object",
                         field="model_options", decide="Use the declared model options object.")
        selected = {k: v for k, v in options.items() if k != "covariance" or not family.allows_covariance}
        if selected:
            spec["model_options"] = selected
        if family.allows_covariance and "covariance" in options:
            if spec.get("covariance") not in (None, options["covariance"]):
                raise refuse(OperationValidationError, "MODEL_OPTIONS_COVARIANCE_CONFLICT",
                             field="covariance", choices=family.genesis_covariances)
            spec["covariance"] = options["covariance"]
    if family.family == OLS_MODEL_TYPE and spec.get("covariance") == "clustered" and "entity_col" in spec:
        spec.setdefault("model_options", {})["cluster"] = spec.pop("entity_col")
    validate_model_genesis_spec(spec, columns=columns, single_model=True)
    return spec


def notebook_genesis(params, columns, *, requires_x=True):
    """Check a single proposed branch against the columns visible at this boundary."""
    from ..model.family import MODEL_FAMILY_CONTRACTS, MODEL_FAMILY_SPEC_FIELDS
    from .contracts import GENESIS_RUN_LEVEL_FIELDS, NOTEBOOK_GENESIS_MODEL_PARAMS
    from .validation import require_source_columns

    model_type = params["model_type"]
    family = MODEL_FAMILY_CONTRACTS.get(model_type)
    allowed = NOTEBOOK_GENESIS_MODEL_PARAMS.union(family.context_spec_fields if family else ())
    unknown = sorted(set(params).difference(allowed))
    if unknown:
        raise refuse(
            OperationValidationError, "model.genesis model_params contains unsupported field(s): " + ", ".join(unknown)
            + ". A single-model option estimates one model from y and x; "
            "propose one option per model, or a composed workflow for several.",
            field="model_params", decide="Bind each model separately using its published fields.",
        )
    columns = set(columns)
    y = params.get("y")
    if not isinstance(y, str) or not y:
        raise refuse(OperationValidationError, "model.genesis model_params must include evidence-backed y",
                     field="y", decide="Select one verified outcome column.")
    require_source_columns([y], columns, "y")
    x = params.get("x", [])
    if family:
        requires_x = family.requires_nonempty_predictors
    if (not isinstance(x, list) or any(not isinstance(item, str) or not item for item in x)
            or (requires_x and not x)):
        raise refuse(OperationValidationError, "model.genesis model_params must include non-empty evidence-backed x",
                     field="x", decide="List the verified predictor columns.")
    require_source_columns(x, columns, "x")
    if "covariance" in params:
        from ...engine.capabilities import COVARIANCE_UI

        if family and not family.allows_covariance:
            raise refuse(OperationValidationError, f"model.genesis {model_type} does not accept OLS covariance settings",
                         field="covariance", decide="Remove the unsupported covariance field.")
        registered = tuple(item["key"] for item in COVARIANCE_UI)
        if params["covariance"] not in registered:
            raise refuse(OperationValidationError, "genesis covariance is not a registered option",
                         field="covariance", choices=family.genesis_covariances if family else registered)
    if family is None:
        if (any(params.get(key) is not None for key in MODEL_FAMILY_SPEC_FIELDS)
                or set(GENESIS_RUN_LEVEL_FIELDS).intersection(params)):
            raise refuse(OperationValidationError, "genesis family and run fields need a model family contract",
                         field="model_type", decide="Select a model that declares the requested fields.")
        return None, {}
    spec = single_model_spec(family, params, branch_id="notebook",
                             fields=(*MODEL_FAMILY_SPEC_FIELDS, *GENESIS_RUN_LEVEL_FIELDS), columns=columns)
    return family, spec


def workflow_authorization(
    *,
    workflow_id: str,
    confirmation_id: str,
    step_id: str,
    plan_fingerprint: str,
) -> dict[str, str]:
    values = {
        "workflow_id": workflow_id,
        "workflow_confirmation_id": confirmation_id,
        "workflow_step_id": step_id,
        "workflow_plan_fingerprint": plan_fingerprint,
    }
    if any(not isinstance(value, str) or not value for value in values.values()):
        raise ValueError("workflow authorization values must be non-empty strings")
    return {
        **values,
        "confirmation_mode": "single_workflow_confirmation",
    }


_TARGET = ("run_id", "node_ref", "artifact_id")


def workflow_proposal_schema() -> dict[str, Any]:
    step = closed_object({
        "step_id": {"type": "string", "minLength": 1},
        "operation_id": {"type": "string", "enum": sorted(workflow_step_operations())},
        "spec": {"type": "object"},
        "depends_on": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "expected_artifacts": {"type": "array", "items": {"type": "string"}},
    }, required=("step_id", "operation_id", "spec"))
    return proposal_schema(
        operation={"const": WORKFLOW_OPERATION_ID}, version={"const": WORKFLOW_OPERATION_VERSION},
        target=reference_schema(_TARGET), preconditions=reference_schema(HEAD_FIELDS),
        changes=closed_object({"steps": {"type": "array", "minItems": 1, "items": step}}),
    )


def validate_workflow_operation(
    target: dict[str, Any],
    preconditions: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    missing_target = {key for key in _TARGET if not target.get(key)}
    if missing_target:
        raise OperationValidationError(
            "operation.multi_step target missing: " + ", ".join(sorted(missing_target))
        )
    missing_preconditions = {key for key in HEAD_FIELDS if not preconditions.get(key)}
    if missing_preconditions:
        raise OperationValidationError(
            "operation.multi_step preconditions missing: "
            + ", ".join(sorted(missing_preconditions))
        )
    if "steps" not in changes:
        raise OperationValidationError(
            "operation.multi_step changes must contain a steps list"
        )
    unknown = set(changes) - {"steps", "workflow_template"}
    if unknown:
        raise OperationValidationError(
            "operation.multi_step changes contain unknown field(s): "
            + ", ".join(sorted(unknown))
        )
    validate_workflow_steps(changes["steps"])
