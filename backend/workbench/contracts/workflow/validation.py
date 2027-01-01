"""Validate model and workflow step semantics against native contracts."""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any

from ...contracts.common.errors import OperationValidationError
from ...contracts.model.family import (
    MODEL_FAMILY_CONTRACTS, MODEL_FAMILY_SPEC_FIELDS, WORKFLOW_SPLIT_KINDS,
    ModelFamilyContract, family_context_columns, model_family_contract, validate_family_options,
)
from ...contracts.common.field_semantics import level_kind, level_problem
from ...refusals import refuse
from .contracts import StepSpecContract, _REPORTED_PERCENTILES, with_field_defaults
from .registry import WORKFLOW_STEP_SPEC_CONTRACTS


def _columns_not_a_model(contract, unknown) -> str:
    """A column-bound step sent a model reference: say it reads columns and how to give that model's.

    Live explore7 cs_ovb on 99e0f8691: diagnostics.vif sent model_ref and run_id of a completed fit.
    """
    roles = ((contract.field_schemas or {}).get("column_bindings") or {}).get("properties") if contract else None
    if not roles or not {"model_ref", "model_run_id", "run_id"} & set(unknown):
        return ""
    return (f" This step reads columns, not a fitted model: bind column_bindings ({', '.join(sorted(roles))}) to "
            "the columns that model used; in the workflow that fits the model, branch_id names its branch.")


def _field_of_a_sibling_step(operation_id: str, unknown: list[str]) -> str:
    """Name the step of the same family that declares a field this one does not, and how to chain it.

    Panel qr55-ask-4684a355 (381): data.aggregate was sent filters four times; filters belong to data.subset.
    """

    family = operation_id.split(".", 1)[0] + "."
    hints = []
    for field_name in unknown:
        owners = sorted(other for other, contract in WORKFLOW_STEP_SPEC_CONTRACTS.items()
                        if other != operation_id and other.startswith(family) and field_name in contract.allowed)
        if owners and len(owners) <= 3:
            hints.append(f"{field_name} is a field of {' or '.join(owners)}")
    if not hints:
        return ""
    return (" " + "; ".join(hints) + ": put it in that step and read its table in this one with "
            "source {from_step: that step's step_id, output: produced_dataset}.")


def genesis_run_params(spec: Mapping[str, Any]) -> dict[str, Any]:
    """Run-level declarations a genesis step carries, for any family.

    These are properties of the *data and how it was collected*, not of the
    model: a sampling design and a measurement level mean the same thing
    whichever estimator reads them. Extracted once here rather than in each
    family's parameter builder, which is where they were being dropped -- an
    Agent could name a design in its plan, the run would succeed, and ordinary
    standard errors would come back with nothing reporting the loss.

    Empty declarations are omitted rather than passed as "": downstream an empty
    string reads as a column literally named "".
    """
    from ...survey.fields import DESIGN_FIELDS

    params: dict[str, Any] = {}
    for key in ("sampling_weight", "frequency_weight", "analysis_weight", *DESIGN_FIELDS):
        value = spec.get(key)
        if isinstance(value, str) and value.strip():
            params[key] = value.strip()
        elif isinstance(value, (list, tuple)) and value:
            params[key] = [str(item) for item in value]
    labels = spec.get("labels")
    if isinstance(labels, Mapping) and labels:
        params["labels"] = dict(labels)
    m = spec.get("multiple_imputations")
    if type(m) is int:
        params["imputation"] = json.dumps({"method": "mice", "m": m})
    by_group = spec.get("by_group")
    if isinstance(by_group, str) and by_group.strip():
        params["by_group"] = json.dumps({"column": by_group.strip()})
    if spec.get("focal_x"):
        params["focal_x"] = list(spec["focal_x"])
    if "estimation_engine" in spec:
        from ...estimation_engine import stored_choice

        engine = stored_choice(spec["estimation_engine"])
        if engine:
            params["estimation_engine"] = engine
    return params


def _validate_multiple_imputations(spec: Mapping[str, Any], family: str) -> None:
    m = spec.get("multiple_imputations")
    if m is None:
        return
    from ...combinators.multiple_imputation import (
        MAX_IMPUTATIONS, MI_VALIDATED, MIN_IMPUTATIONS, validated_text,
    )

    if type(m) is not int or not MIN_IMPUTATIONS <= m <= MAX_IMPUTATIONS:
        raise OperationValidationError(
            f"model.genesis multiple_imputations must be an integer from {MIN_IMPUTATIONS} to {MAX_IMPUTATIONS}"
        )
    if family not in {validated_family for validated_family, _ in MI_VALIDATED}:
        raise OperationValidationError(
            f"model.genesis multiple imputation is not offered for {family} yet: pooling it has not "
            f"been checked against a reference implementation. Offered for: {validated_text()}."
        )
    if any(str(spec.get(key) or "").strip() for key in ("sampling_weight", "survey_strata_col", "survey_psu_col")):
        raise OperationValidationError(
            "model.genesis multiple imputation with a sampling design is not supported yet"
        )


def _validate_by_group(spec: Mapping[str, Any], family: str) -> None:
    column = spec.get("by_group")
    if column is None:
        return
    from ...combinators.by_group import BY_GROUP_OPEN

    if not isinstance(column, str) or not column or column != column.strip():
        raise OperationValidationError("model.genesis by_group must name one grouping column without surrounding spaces")
    if family not in BY_GROUP_OPEN:
        offered = ", ".join(sorted(name for name in BY_GROUP_OPEN if "." not in name))
        raise OperationValidationError(
            f"model.genesis by_group is not offered for {family} yet. Offered for: {offered}."
        )
    if spec.get("multiple_imputations") is not None:
        raise OperationValidationError(
            "model.genesis by_group cannot be combined with multiple_imputations yet"
        )
    for branch in spec.get("branches") or ():
        if isinstance(branch, Mapping) and (
            branch.get("outcome") == column or column in (branch.get("predictors") or ())
        ):
            raise OperationValidationError(
                f"model.genesis by_group column {column} cannot also be the outcome or a predictor"
            )


def _check_cluster_option(contract, covariance, options, explicit) -> None:
    """A family that names its cluster column in model_options.cluster needs it exactly when it clusters."""
    if "cluster" not in contract.model_options_fields:
        return
    if covariance == "clustered" and not options.get("cluster"):
        raise ValueError(f"clustered {contract.family} standard errors need the cluster column in model_options.cluster")
    if covariance != "clustered" and options.get("cluster") is not None:
        raise ValueError(f"model_options.cluster applies only to covariance clustered; covariance is {covariance if explicit else 'not set'}; set covariance clustered to cluster by {options['cluster']}")


CLUSTER_RERUN_HINT = " Inspect model.rerun on a conventional fit for clustered inference."


def validate_model_genesis_spec(spec: Mapping[str, Any], *, columns=None, single_model=False) -> ModelFamilyContract:
    """Validate family-owned Genesis semantics and return its exact contract."""

    contract = model_family_contract(spec.get("model_family"))
    if single_model:
        from .options import draft_family

        contract = draft_family(contract)
    branches = spec.get("branches")
    if not isinstance(branches, list) or not branches:
        raise OperationValidationError("model.genesis step requires a non-empty branches list")
    from ...estimation_engine import EstimationEngineError, validate_genesis_estimation_engine

    try:
        validate_genesis_estimation_engine(spec)
    except EstimationEngineError as exc:
        raise OperationValidationError(str(exc)) from exc
    for branch in branches:
        if not isinstance(branch, Mapping):
            raise OperationValidationError("each model branch must be an object")
        stray = sorted([key for key in ("model_family", *MODEL_FAMILY_SPEC_FIELDS) if key in branch
                        and branch[key] != spec.get(key)]
                       + (["model_options"] if (branch.get("model_options") or {})
                          not in ({}, spec.get("model_options") or {}) else []))
        if stray:
            raise OperationValidationError(
                f"model branch {branch.get('branch_id')} sets {', '.join(stray)}, which apply to the whole "
                "model.genesis step; put shared values on step.spec, and fit different values as their own "
                "model.genesis step")
    dimensions = _genesis_dimensions(spec, contract, columns is not None)
    from ..model.setting_use import validate_genesis_design

    try:
        validate_genesis_design(contract, spec, branches)
    except ValueError as exc:
        raise refuse(OperationValidationError, str(exc), decide="Correct the named settings or select a compatible estimator.") from exc
    _validate_branches(spec, contract, dimensions)
    if "focal_x" in spec:
        from ...lineage.role_inputs_from_ctx import STRUCTURAL_FOCAL_FAMILIES
        from ...lineage.role_layer import canonicalize_focal_x

        focus = spec["focal_x"]
        if (contract.family in STRUCTURAL_FOCAL_FAMILIES or not isinstance(focus, list) or not focus
                or not all(isinstance(name, str) and name.strip() for name in focus)
                or len(set(focus)) != len(focus)
                or any(set(canonicalize_focal_x(focus, b["predictors"])) != set(focus) for b in branches)):
            raise refuse(OperationValidationError,
                         "focal_x requires distinct declared predictors shared by every branch.",
                         field="focal_x", decide=("Use the structural roles of this method and omit focal_x."
                             if contract.family in STRUCTURAL_FOCAL_FAMILIES else
                             "Select only explicitly requested predictors common to every branch, or omit focal_x."))
    declared = family_context_columns(contract, spec)
    if contract.validate_spec is not None:
        try:
            contract.validate_spec(spec)
        except OperationValidationError as exc:
            if contract.column_variants:
                from ...refusals import with_fix

                key, variants = contract.column_variants
                choices = [name for name, _ in variants]
                if choices and spec.get(key) not in choices:
                    with_fix(exc, field=key, choices=choices)
            raise
    if columns is not None:
        require_source_columns(declared, columns, "family fields")
        if spec.get("by_group") is not None:
            require_source_columns([spec["by_group"]], columns, "by_group")
    return contract


class GenesisColumnError(OperationValidationError):
    def __init__(self, role, missing):
        super().__init__(f"model.genesis {role} not present in verified columns: " + ", ".join(missing))
        self.details = {"column": missing[0]} if role == "y" else {"columns": missing}


def require_source_columns(names, columns, role):
    missing = sorted(set(names).difference(columns))
    if missing:
        raise GenesisColumnError(role, missing)


def _genesis_dimensions(spec, contract, evidence_bound):
    validate_family_options(spec, contract)
    _validate_multiple_imputations(spec, contract.family)
    _validate_by_group(spec, contract.family)
    weight_kind = spec.get("weight_kind")
    if weight_kind is not None:
        if weight_kind not in ("sampling", "analysis", "frequency"):
            raise OperationValidationError(
                "model.genesis weight_kind must be sampling, analysis, or frequency"
            )
        if weight_kind not in contract.allows_weights:
            raise OperationValidationError(
                f"model.genesis {contract.family} does not accept weight_kind {weight_kind}"
            )
    split_kind = spec.get("split_kind")
    if split_kind is not None:
        if split_kind not in WORKFLOW_SPLIT_KINDS:
            raise OperationValidationError(
                "model.genesis split_kind must be " + ", ".join(WORKFLOW_SPLIT_KINDS)
            )
        if split_kind not in contract.supported_split_kinds:
            raise OperationValidationError(
                f"model.genesis {contract.family} does not accept split_kind {split_kind}"
            )
    declared_family_fields = {
        field_name
        for field_name in MODEL_FAMILY_SPEC_FIELDS
        if spec.get(field_name) is not None
    }
    unexpected_family_fields = sorted(
        declared_family_fields - set(contract.context_spec_fields)
    )
    family_fields = set(contract.required_spec_fields) | set(contract.forbidden_spec_fields)
    dimensions: dict[str, str | None] = {}
    for field_name in family_fields:
        value = spec.get(field_name)
        if value is not None and (not isinstance(value, str) or not value):
            raise OperationValidationError(
                f"model.genesis {field_name} must be a non-empty string"
            )
        dimensions[field_name] = value
    forbidden = [field_name for field_name in contract.forbidden_spec_fields if dimensions[field_name] is not None]
    if forbidden:
        raise OperationValidationError(
            (contract.forbidden_spec_fields_message
             or "model.genesis contains a field the selected family does not accept")
            + _forbidden_field_alternatives(contract, spec, forbidden)
        )
    if unexpected_family_fields:
        raise OperationValidationError(
            f"model.genesis {contract.family} does not accept "
            + ", ".join(unexpected_family_fields)
        )
    required_values = [dimensions[field_name] for field_name in contract.required_spec_fields]
    missing_required = (
        contract.required_spec_field_mode == "all" and any(value is None for value in required_values)
    ) or (
        contract.required_spec_field_mode == "any" and contract.required_spec_fields and not any(required_values)
    )
    if missing_required:
        if evidence_bound and contract.required_spec_field_mode == "any":
            raise refuse(
                OperationValidationError,
                f"model.genesis {contract.family} requires an evidence-backed " + " or ".join(contract.required_spec_fields),
                field="model_params", decide="Bind at least one declared dimension to a verified column.",
            )
        raise OperationValidationError(
            contract.missing_required_fields_message
            or "model.genesis is missing a family-required field"
        )
    return dimensions


def _validate_branches(spec, contract, dimensions):
    from ...model_terms import ModelTermError, validate_branch_terms
    from ...research_contracts import structure_key
    from ...research_specifications import FROZEN_BRANCH_FIELDS, frozen_branch_spec

    seen = set()
    specifications = {}
    for branch in spec["branches"]:
        branch_id = branch.get("branch_id")
        if not isinstance(branch_id, str) or not branch_id.strip():
            raise OperationValidationError("each model branch requires a branch_id")
        if branch_id in seen:
            raise OperationValidationError(f"duplicate model branch_id: {branch_id}")
        seen.add(branch_id)
        predictors = branch.get("predictors")
        if not isinstance(predictors, list) or (
            contract.requires_nonempty_predictors and not predictors
        ):
            declared = [str(item.get("column")) for item in branch.get("polynomials") or ()
                        if isinstance(item, dict) and item.get("column")]
            raise OperationValidationError(
                f"model branch {branch_id} requires predictors"
                + (f", and its polynomial column(s) must be among them: {', '.join(declared)}" if declared else "")
            )
        if not isinstance(branch.get("outcome"), str) or not branch["outcome"].strip():
            raise OperationValidationError(f"model branch {branch_id} requires an outcome")
        if branch.get("outcome") in predictors:
            raise OperationValidationError(
                f"model branch {branch_id} outcome must not also be a predictor"
            )
        if not contract.allows_categorical_terms and branch.get("categorical"):
            raise OperationValidationError(
                f"model.genesis {contract.family} does not accept categorical expansion"
            )
        if not contract.allows_polynomial_terms and branch.get("polynomials"):
            raise OperationValidationError(
                f"model.genesis {contract.family} does not accept polynomial expansion"
            )
        try:
            validate_branch_terms(branch)
        except ModelTermError as exc:
            raise OperationValidationError(
                f"model branch {branch_id}: {exc}"
            ) from exc
        if "interactions" in contract.model_options_fields and "categorical" in contract.model_options_fields:
            from ...engine.packs.anova.estimation import validate_anova_model_options

            try:
                validate_anova_model_options(spec.get("model_options"), predictors=predictors)
            except ValueError as exc:
                raise refuse(OperationValidationError, f"model branch {branch_id}: {exc}", field="model_options",
                             decide="Select declared predictors for all factors and interactions.") from exc
        frozen = frozen_branch_spec(spec, branch, contract)
        _validate_branch_covariance(spec, branch, contract, dimensions, branch_id, frozen)
        signature = structure_key({key: frozen[key] for key in FROZEN_BRANCH_FIELDS}, None)
        if signature is None:
            raise OperationValidationError("model branch requires serializable parameters")
        twin = specifications.get(signature)
        if twin is not None:
            raise OperationValidationError(
                f"model branches {twin} and {branch_id} have the same specification and would give the same "
                "fit; branches differ in outcome, predictors or terms. Fit another family or other panel "
                "effects as its own model.genesis step")
        specifications[signature] = branch_id


def _validate_branch_covariance(spec, branch, contract, dimensions, branch_id, frozen):
    from ..model.ols import OLS_HAC_FIELDS, PANEL_COVARIANCE_FAMILIES
    from .options import covariance_validators

    if not contract.allows_covariance:
        if branch.get("covariance") is not None or spec.get("covariance") is not None:
            raise OperationValidationError(f"model.genesis {contract.family} does not accept OLS covariance settings")
        return
    covariance = frozen["covariance"]
    options = spec.get("model_options") or {}
    try:
        validate = covariance_validators().get(contract.family)
        if validate is not None:
            panel = contract.family in PANEL_COVARIANCE_FAMILIES
            fields = ("cluster", *OLS_HAC_FIELDS) if panel else OLS_HAC_FIELDS
            validate({"covariance": covariance, **{key: options[key] for key in fields if key in options}},
                     family=contract.family)
            if not panel:
                _check_cluster_option(contract, covariance, options,
                                      branch.get("covariance") is not None or spec.get("covariance") is not None)
    except ValueError as error:
        raise OperationValidationError(f"model branch {branch_id}: {error}") from error
    if covariance not in contract.genesis_covariances:
        if covariance == "clustered":
            raise OperationValidationError(
                f"model.genesis {contract.family} cannot bind clustered covariance in branch {branch_id}."
                + (CLUSTER_RERUN_HINT if contract.clustered_rerun else " No cluster column is supported.")
            )
        raise refuse(OperationValidationError,
                     f"model branch {branch_id} covariance must be one of: " + ", ".join(contract.genesis_covariances),
                     field="covariance", choices=contract.genesis_covariances)
    if (
        contract.cluster_requires_entity
        and covariance == "clustered"
        and not dimensions.get("entity_col")
        and not options.get("cluster")
    ):
        raise OperationValidationError(
            f"model.genesis {contract.family} clusters its standard errors by entity: set entity_col, "
            "name another cluster column in model_options.cluster, or choose covariance robust"
        )


def _forbidden_field_alternatives(contract, spec: Mapping[str, Any], forbidden: list[str]) -> str:
    """Name the families that take the refused fields, and the option that carries a cluster column."""
    takers = sorted(family for family, other in MODEL_FAMILY_CONTRACTS.items()
                    if set(forbidden) & set(other.context_spec_fields))
    options = spec.get("model_options") if isinstance(spec.get("model_options"), Mapping) else {}
    cluster = spec.get("entity_col") if "entity_col" in forbidden else None
    return ("" if not takers else f" Families that take {', '.join(forbidden)}: {', '.join(takers)}.") + (
        f" To cluster this {contract.family} fit by {cluster}, send model_options "
        + json.dumps({**options, "cluster": cluster}, ensure_ascii=False) + " and leave entity_col out."
        if cluster and "cluster" in contract.model_options_fields and "cluster" not in options else "")

class WorkflowExplorations:
    """Build the same typed requests for admission, parallel and serial execution."""

    @staticmethod
    def validate(spec):
        from ...statistical_exploration_spec import ExplorationSpec

        if spec.get("operation") not in ExplorationSpec.READ_ONLY:
            raise ValueError("Select a read-only exploration. Use statistical.derive_boolean for a new column.")
        if "plots" not in spec:
            return (ExplorationSpec.from_dict(spec),)
        plots = spec["plots"]
        if spec.get("operation") != "scatter" or not isinstance(plots, list) or not plots:
            raise ValueError("scatter step requires a non-empty plots list")
        options = spec.get("options") or {}
        if extras := set(options) - {"missing_policy"}:
            raise ValueError(f"scatter plots do not support options: {', '.join(sorted(extras))}")
        requests = []
        for plot in plots:
            if not isinstance(plot, Mapping) or set(plot) != {"x_column", "y_column"}:
                raise ValueError("each plot requires x_column and y_column")
            requests.append(ExplorationSpec.from_dict({
                **spec, "selected_columns": (plot["x_column"], plot["y_column"]), "options": {**options, **plot}}))
        if spec.get("selected_columns") and set(spec["selected_columns"]) != {
                column for request in requests for column in request.selected_columns}:
            raise ValueError("scatter selected_columns must match the requested plots")
        return tuple(requests)


def workflow_explorations(spec):
    from ...research_contracts import validated_input

    request = {key: value for key, value in spec.items() if key not in ("source", "source_artifact_fingerprint", "data_input_fingerprint")}
    return validated_input(WorkflowExplorations, request, WORKFLOW_STEP_SPEC_CONTRACTS.revision)


def _validate_step_spec(operation_id: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    """Return the exact spec checked against the declared contract."""
    contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation_id)
    spec = with_field_defaults(contract, spec)
    _validate_shape(operation_id, spec, contract)
    _validate_operation(operation_id, spec, contract.semantic_validator_key if contract else None)
    return spec


def _validate_shape(operation_id, spec, contract):
    allowed = contract.allowed if contract is not None else frozenset()
    unknown = sorted(set(spec) - allowed - {"source_artifact_fingerprint"})
    if unknown:
        guidance = (
            ". Read inspect_operation_contract with operation_id=operation.multi_step and "
            f"step_operation_ids={json.dumps([operation_id])} for its registered spec and nested field_schemas."
        ) if contract is not None else ""
        raise OperationValidationError(
            f"{operation_id} spec contains unsupported field(s): "
            + ", ".join(unknown)
            + ". Supported fields: "
            + ", ".join(sorted(allowed))
            + guidance
            + _field_of_a_sibling_step(operation_id, unknown)
            + _columns_not_a_model(contract, unknown)
        )
    if contract is not None:
        missing = sorted(contract.missing_fields(spec))
        if missing:
            raise OperationValidationError(
                f"{operation_id} spec is missing required field(s): "
                + ", ".join(missing)
            )
        _validate_declared_field_types(operation_id, spec, contract)
        _validate_declared_levels(operation_id, spec, contract)


def _validate_operation(operation_id, spec, validator_key):
    if validator_key and validator_key.startswith("data."):
        _validate_data_management_step(operation_id, spec)
        return
    if validator_key == "capability_factory.custom_operation":
        return
    if validator_key == "postestimation":
        from ...postestimation.workflow_steps import validate_postestimation_spec

        validate_postestimation_spec(operation_id, spec)
        return
    if validator_key in {"p7.pack", "workflow_capability"}:
        try:
            WORKFLOW_STEP_SPEC_CONTRACTS.resolve(operation_id).request(spec)
        except Exception as exc:
            label = f"{operation_id} P7 pack" if validator_key == "p7.pack" else f"workflow capability {operation_id}"
            raise OperationValidationError(f"invalid {label} spec: {exc}") from exc
        return
    if validator_key == "statistical.exploration":
        _validate_exploration(spec)
    elif validator_key in ("statistical.derive_boolean", "statistical.derive_numeric", "statistical.derived_group_summarize"):
        _validate_recipes(spec, validator_key.split(".")[-1])
    elif validator_key == "model.genesis":
        validate_model_genesis_spec(spec)
    elif validator_key == "model.joint_f_test":
        _validate_joint_test(spec)
    elif validator_key == "model.quadratic_stationary_point":
        column = spec.get("column")
        if not isinstance(column, str) or not column:
            raise OperationValidationError(
                "model.quadratic_stationary_point column must be a non-empty string"
            )
    elif validator_key == "model.white_test":
        branch_id = spec.get("branch_id")
        if not isinstance(branch_id, str) or not branch_id:
            raise OperationValidationError(
                "model.white_test branch_id must be a non-empty string"
            )


def _validate_exploration(spec):
    group_by = (spec.get("options") or {}).get("group_by")
    if group_by is not None and not isinstance(group_by, str):
        raise OperationValidationError(
            "statistical.explore spec.options.group_by accepts one column name (string). "
            "For joint groups, if data.aggregate is permitted, use its spec.group_by list "
            "and spec.aggregations entries {column, func, output} (e.g. mean or count). "
            "Keep row-level fits on their original input. For grouped summaries you can also "
            "filter each stratum with spec.filters and group by the remaining column."
        )
    try:
        workflow_explorations(spec)
    except (KeyError, TypeError, ValueError) as exc:
        raise OperationValidationError(f"invalid statistical.explore spec: {exc}") from exc


def _validate_joint_test(spec):
    selectors = spec.get("term_selectors")
    if not isinstance(selectors, list) or not selectors:
        raise OperationValidationError(
            "model.joint_f_test requires a non-empty term_selectors list"
        )
    seen: set[tuple[str, str]] = set()
    for selector in selectors:
        if not isinstance(selector, Mapping):
            raise OperationValidationError(
                "each model.joint_f_test term selector must be an object"
            )
        unknown = sorted(set(selector) - {"kind", "column"})
        if unknown:
            raise OperationValidationError(
                "model.joint_f_test term selector contains unsupported field(s): "
                + ", ".join(unknown)
            )
        kind = selector.get("kind")
        column = selector.get("column")
        if kind not in ("linear", "categorical", "polynomial"):
            raise OperationValidationError(
                "model.joint_f_test selector kind must be linear, categorical, or polynomial"
            )
        if not isinstance(column, str) or not column:
            raise OperationValidationError(
                "model.joint_f_test selector column must be a non-empty string"
            )
        identity = (kind, column)
        if identity in seen:
            raise OperationValidationError(
                "model.joint_f_test contains a duplicate term selector: "
                f"{kind}:{column}"
            )
        seen.add(identity)


def _validate_numeric_recipe(recipe):
    if set(recipe) != {"operator", "input_columns", "output_name"}:
        raise OperationValidationError(
            "derive_numeric recipe must contain only operator, input_columns, output_name "
            f"(got: {', '.join(sorted(map(str, recipe)))}); operator is natural_log or multiply"
        )
    operator = recipe.get("operator")
    inputs = recipe.get("input_columns")
    if operator not in ("natural_log", "multiply"):
        raise OperationValidationError(
            "derive_numeric operator must be natural_log or multiply"
        )
    if not isinstance(inputs, list) or any(
        not isinstance(column, str) or not column for column in inputs
    ):
        raise OperationValidationError(
            "derive_numeric input_columns must be a non-empty list of column names"
        )
    expected_count = 1 if operator == "natural_log" else 2
    if len(inputs) != expected_count or len(set(inputs)) != len(inputs):
        raise OperationValidationError(
            f"derive_numeric {operator} requires {expected_count} distinct input column(s)"
            + (_self_product_hint(inputs) if operator == "multiply" else "")
        )


def _validate_recipes(spec, kind):
    from ...statistical_exploration_spec import ExplorationSpec, derived_definition, quantile_method, valid_output_name

    field = "groups" if kind == "derived_group_summarize" else "recipes"
    recipes = spec.get(field)
    if not isinstance(recipes, list) or not recipes:
        raise OperationValidationError(f"{kind} step requires a non-empty {field} list")
    names = set()
    for recipe in recipes:
        if not isinstance(recipe, Mapping):
            raise OperationValidationError(f"each {kind} {field[:-1]} must be an object")
        if kind == "derive_numeric":
            _validate_numeric_recipe(recipe)
        else:
            if set(recipe) != {"source_column", "comparison", "percentile", "output_name"}:
                raise OperationValidationError(
                    f"{kind} requires exactly source_column, comparison, percentile and output_name")
            percentile = recipe.get("percentile")
            if type(percentile) is not int or percentile not in _REPORTED_PERCENTILES:
                raise refuse(OperationValidationError, f"{kind} percentile must be one of the reported "
                             "percentiles (as a whole number, not a fraction): "
                             + ", ".join(map(str, _REPORTED_PERCENTILES)) + f" (got: {percentile!r})",
                             field="percentile", choices=_REPORTED_PERCENTILES)
            try:
                derived_definition(recipe)
            except ValueError as error:
                raise OperationValidationError(f"{kind}: {error}") from error
        name = recipe.get("output_name")
        if kind == "derive_numeric" and not valid_output_name(name):
            raise OperationValidationError(f"{kind} output_name must be a valid column name")
        if name in names:
            raise OperationValidationError(f"{kind} output_name is duplicated: {name}")
        names.add(name)
    try:
        if field == "groups":
            if not spec.get("summarize_columns"):
                raise OperationValidationError("derived_group_summarize requires summarize_columns")
            ExplorationSpec.from_dict({**spec, "operation": "summarize", "selected_columns": spec["summarize_columns"]})
        elif kind == "derive_boolean":
            quantile_method(spec)
    except ValueError as error:
        raise OperationValidationError(str(error)) from error


def _schema_value_matches(value: Any, schema: Mapping[str, Any]) -> bool:
    """Small closed-schema evaluator for workflow declarations."""

    if not isinstance(schema, Mapping):
        return False
    if value is None and schema.get("nullable") is True:
        const = schema.get("const")
        if const is not None and value != const:
            return False
        return True
    if "const" in schema:
        expected = schema["const"]
        if type(value) is not type(expected) or value != expected:
            return False
    if "enum" in schema:
        if not any(type(value) is type(candidate) and value == candidate for candidate in schema["enum"]):
            return False
    for union_key in ("oneOf", "anyOf"):
        if union_key in schema:
            matches = sum(
                _schema_value_matches(value, candidate)
                for candidate in schema[union_key]
            )
            if union_key == "oneOf" and matches != 1:
                return False
            if union_key == "anyOf" and matches == 0:
                return False
    declared_type = schema.get("type")
    if declared_type is not None:
        types = declared_type if isinstance(declared_type, list) else [declared_type]
        if not any(
            {
                "object": isinstance(value, Mapping),
                "array": isinstance(value, list),
                "string": isinstance(value, str) and not isinstance(value, bool),
                "boolean": type(value) is bool,
                "integer": type(value) is int,
                "number": (isinstance(value, (int, float)) and not isinstance(value, bool)),
                "null": value is None,
            }.get(type_name, False)
            for type_name in types
        ):
            return False
    if isinstance(value, str) and "minLength" in schema and len(value) < schema["minLength"]:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return False
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            return False
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            return False
        if schema.get("uniqueItems") and len({repr(item) for item in value}) != len(value):
            return False
        item_schema = schema.get("items")
        if item_schema is not None and any(
            not _schema_value_matches(item, item_schema) for item in value
        ):
            return False
    if isinstance(value, Mapping):
        required = schema.get("required", [])
        if any(field_name not in value for field_name in required):
            return False
        properties = schema.get("properties", {})
        if not isinstance(properties, Mapping):
            return False
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                if not _schema_value_matches(item, properties[key]):
                    return False
            elif additional is False:
                return False
            elif isinstance(additional, Mapping) and not _schema_value_matches(item, additional):
                return False
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            return False
    return True


_MAX_SCHEMA_PROBLEMS = 8


def _schema_mismatch(value: Any, schema: Mapping[str, Any], path: str) -> str:
    """Where a value leaves its closed schema, for the refusal message.

    Only called after ``_schema_value_matches`` has said no. Names every failing member,
    so one retry can fix them all, and what is allowed in each.
    """

    problems = list(dict.fromkeys(_schema_mismatches(value, schema, path)))
    shown = problems[:_MAX_SCHEMA_PROBLEMS]
    more = len(problems) - len(shown)
    return "; ".join(shown) + (f"; and {more} more" if more else "")


def _schema_mismatches(value: Any, schema: Mapping[str, Any], path: str) -> list[str]:
    if isinstance(value, Mapping) and isinstance(schema.get("properties"), Mapping):
        properties = schema["properties"]
        problems = [f"{path}.{name} is required" for name in schema.get("required", []) if name not in value]
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                if not _schema_value_matches(item, properties[key]):
                    problems += _schema_mismatches(item, properties[key], f"{path}.{key}")
            elif additional is False:
                problems.append(f"{path}.{key} is not a field here; allowed: {', '.join(sorted(properties))}")
            elif isinstance(additional, Mapping) and not _schema_value_matches(item, additional):
                problems += _schema_mismatches(item, additional, f"{path}.{key}")
        if problems:
            return problems
    alternatives = schema.get("anyOf")
    if isinstance(alternatives, list):
        same_kind = [branch for branch in alternatives
                     if isinstance(branch, Mapping) and branch.get("type") == _json_kind(value)]
        if len(same_kind) == 1:
            return _schema_mismatches(value, same_kind[0], path)
    if isinstance(value, list) and isinstance(schema.get("items"), Mapping):
        problems = []
        for index, item in enumerate(value):
            if not _schema_value_matches(item, schema["items"]):
                problems += _schema_mismatches(item, schema["items"], f"{path}[{index}]")
        if problems:
            return problems
    return [_schema_leaf_mismatch(value, schema, path)]


def _json_kind(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    return {str: "string", list: "array", type(None): "null"}.get(type(value), "object" if isinstance(value, Mapping) else "")


def _self_product_hint(columns: Any) -> str:
    """A column multiplied by itself is a model term, not a derived column."""
    names = [item for item in columns if isinstance(item, str)] if isinstance(columns, list) else []
    column = names[0] if names and (len(names) == 1 or len(set(names)) < len(names)) else "<column>"
    return (f" A column times itself is a polynomial model term: add polynomials [{{\"column\": \"{column}\", "
            "\"degree\": 2}] to the model.genesis branch instead of deriving a column.")


def _schema_leaf_mismatch(value: Any, schema: Mapping[str, Any], path: str) -> str:
    if "enum" in schema:
        return f"{path} must be one of: {', '.join(map(str, schema['enum']))}"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path} must be at least {schema['minimum']}"
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            return f"{path} must be greater than {schema['exclusiveMinimum']}"
    if isinstance(value, list):
        if schema.get("uniqueItems") and len({repr(item) for item in value}) < len(value):
            return f"{path} must not contain duplicates"
        if "minItems" in schema and len(value) < schema["minItems"]:
            hint = schema.get("description")
            return f"{path} needs at least {schema['minItems']} item(s)" + (f". {hint}" if hint else "")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return f"{path} allows at most {schema['maxItems']} item(s)"
    if isinstance(value, (str, list)) and ("minLength" in schema or "minItems" in schema):
        return f"{path} is too short"
    if "const" in schema:
        return f"{path} must be {schema['const']!r}"
    if "type" in schema:
        return f"{path} must be {schema['type']}" + (" or null" if schema.get("nullable") else "")
    kinds = [str(branch["type"]) for branch in schema.get("anyOf", ()) if isinstance(branch, Mapping) and "type" in branch]
    if kinds:
        return f"{path} must be " + " or ".join(dict.fromkeys(kinds))
    return f"{path} does not match its closed schema"


def _validate_data_management_step(operation_id: str, spec: Mapping[str, Any]) -> None:
    """Validate semantic choices that JSON shape alone cannot express."""

    operation = operation_id.removeprefix("data.")
    from ...data_operation_registry import get_data_operation

    declared = get_data_operation(operation)
    if declared is not None:
        try:
            declared.validate(spec)
        except ValueError as exc:
            raise OperationValidationError(f"{operation_id}: {exc}") from exc
        return

    def text(value: Any, label: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise OperationValidationError(f"{operation_id} {label} must be a non-empty string")
        return value

    def strings(value: Any, label: str) -> list[str]:
        if not isinstance(value, list) or not value or any(
            not isinstance(item, str) or not item.strip() for item in value
        ):
            raise OperationValidationError(f"{operation_id} {label} must be a non-empty string list")
        if len(set(value)) != len(value):
            raise OperationValidationError(f"{operation_id} {label} must not contain duplicates"
                                           + (_self_product_hint(value) if label == "inputs" else ""))
        return list(value)

    if operation == "feature_recipe":
        recipe_operation = spec.get("recipe_operation_id")
        inputs = strings(spec.get("inputs"), "inputs")
        parameters = spec.get("parameters")
        if not isinstance(parameters, Mapping):
            raise OperationValidationError(f"{operation_id} parameters must be an object")
        contract = WORKFLOW_STEP_SPEC_CONTRACTS[operation_id]
        branch = next((branch for branch in contract.spec_branches
                       if branch["properties"]["recipe_operation_id"]["const"] == recipe_operation), None)
        if branch is None:
            raise OperationValidationError(f"{operation_id} recipe operation is not registered")
        parameter_schema = branch["properties"]["parameters"]
        allowed = set(parameter_schema["properties"])
        required = set(parameter_schema["required"])
        hint = (f" Allowed parameters: {', '.join(sorted(allowed))}."
                f" Required parameters: {', '.join(sorted(required))}.")
        if recipe_operation == "derived_variable":
            hint += " derived_variable computes inputs[0] <operator> inputs[1]: the operands are the inputs, in order."
            if _asks_for_division(parameters):
                hint += (" Division is its own recipe: recipe_operation_id ratio with parameters "
                         + json.dumps({"numerator": inputs[0], "denominator": inputs[-1], "zero_policy": "fail_closed"})
                         + "; it refuses a zero or missing denominator.")
        unknown = set(parameters) - allowed
        missing = required - set(parameters)
        if unknown or missing:
            problems = []
            if unknown:
                problems.append(f"unsupported fields: {sorted(unknown)}")
            if missing:
                problems.append(f"missing fields: {sorted(missing)}")
            raise OperationValidationError(
                f"{operation_id} {recipe_operation} parameters contain {'; '.join(problems)}.{hint}"
            )
        if not _schema_value_matches(parameters, parameter_schema):
            raise OperationValidationError(
                f"{operation_id} {recipe_operation} "
                + _schema_mismatch(parameters, parameter_schema, "parameters") + "." + hint
            )
        if recipe_operation in {"interaction", "ratio"} and len(inputs) != 2:
            raise OperationValidationError(f"{operation_id} {recipe_operation} requires two inputs"
                                           + (_self_product_hint(inputs) if recipe_operation == "interaction" else ""))
        if recipe_operation in {"log", "recode"} and len(inputs) != 1:
            raise OperationValidationError(f"{operation_id} {recipe_operation} requires one input")
        if recipe_operation == "derived_variable" and len(inputs) != 2:
            raise OperationValidationError(f"{operation_id} derived_variable requires two inputs"
                                           + (_self_product_hint(inputs) if parameters.get("operator") == "multiply" else ""))
        for key in ("left", "right", "input", "numerator", "denominator"):
            if key in parameters and parameters[key] not in inputs:
                raise OperationValidationError(
                    f"{operation_id} parameter {key} is {parameters[key]!r}; it must be one of inputs "
                    f"{list(inputs)}. Parameters name columns and are not evaluated as expressions: "
                    "build that column in an earlier step and read it."
                )
        for policy_name in ("missing_policy", "outlier_policy"):
            if policy_name in spec and spec[policy_name] == "silent":
                raise OperationValidationError(
                    f"{operation_id} {policy_name} cannot be silent"
                )
        return


def _validate_declared_field_types(
    operation_id: str,
    spec: Mapping[str, Any],
    contract: StepSpecContract,
) -> None:
    """Apply the declaration's top-level and nested closed schema."""

    for field_name, type_name in contract.field_types.items():
        if field_name not in spec or spec[field_name] is None:
            continue
        value = spec[field_name]
        valid = {
            "string": isinstance(value, str) and not isinstance(value, bool),
            "nullable_string": (
                value is None
                or (isinstance(value, str) and not isinstance(value, bool))
            ),
            "list": isinstance(value, list),
            "object": isinstance(value, Mapping),
            "number": (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(float(value))
            ),
            "integer": isinstance(value, int) and not isinstance(value, bool),
            "boolean": isinstance(value, bool),
        }.get(type_name)
        if valid is None:
            raise OperationValidationError(
                f"{operation_id} contract declares unsupported field type: {type_name}"
            )
        if not valid:
            raise OperationValidationError(
                f"{operation_id} field {field_name} must be a {type_name}"
            )
    invalid = [
        (field_name, enum_values)
        for field_name, enum_values in contract.field_enums.items()
        if field_name in spec and spec[field_name] is not None and spec[field_name] not in enum_values
    ]
    problems = [f"{field_name} must be one of: " + ", ".join(values) for field_name, values in invalid] + [
        _schema_mismatch(spec[field_name], schema, field_name)
        for field_name, schema in contract.field_schemas.items()
        if field_name in spec and spec[field_name] is not None
        and not _schema_value_matches(spec[field_name], schema)
    ]
    if problems:
        repeated_operand = ("inputs must not contain duplicates" in problems
                            and spec.get("recipe_operation_id") in {"interaction", "derived_variable"})
        error = OperationValidationError(f"{operation_id} field " + "; ".join(problems)
                                         + (_self_product_hint(spec.get("inputs")) if repeated_operand else ""))
        if invalid:
            from ...refusals import with_fix

            field, choices = invalid[0]
            with_fix(error, field=field, choices=choices)
        raise error


def _level_problems(value: Any, schema: Any, path: str) -> list[str]:
    if not isinstance(schema, Mapping):
        return []
    kind = level_kind(schema)
    if kind is not None:
        problem = level_problem(path, kind, value)
        return [problem] if problem else []
    properties = schema.get("properties")
    if isinstance(value, Mapping) and isinstance(properties, Mapping):
        return [problem for key, item in value.items() if key in properties
                for problem in _level_problems(item, properties[key], f"{path}.{key}")]
    if isinstance(value, list) and isinstance(schema.get("items"), Mapping):
        return [problem for index, item in enumerate(value)
                for problem in _level_problems(item, schema["items"], f"{path}[{index}]")]
    return []


def _validate_declared_levels(operation_id: str, spec: Mapping[str, Any], contract: StepSpecContract) -> None:
    """Refuse a significance level above 0.5 or a confidence level below 0.5, naming the value meant.

    alpha=0.95 computes a 5% interval and confidence_level=0.05 a 5% one: each is the other kind's number
    written under this field's name. The declared marker decides which fields are levels, never the name:
    alpha is also a smoothing weight and a penalty.
    """

    problems = [problem for name, schema in contract.field_schemas.items() if spec.get(name) is not None
                for problem in _level_problems(spec[name], schema, name)]
    if problems:
        raise OperationValidationError(f"{operation_id} field " + "; ".join(problems))


_DIVISION_OPERATORS = frozenset({"divide", "division", "div", "ratio", "/", "÷", "quotient"})


def _asks_for_division(parameters: Mapping[str, Any]) -> bool:
    """A derived_variable written as a division: a division operator, or numerator and denominator parameters."""

    operator = parameters.get("operator")
    return ((isinstance(operator, str) and operator.strip().lower() in _DIVISION_OPERATORS)
            or {"numerator", "denominator"} <= set(parameters))
