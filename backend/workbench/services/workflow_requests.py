"""Declared input shapes and request validation for composable methods."""
from __future__ import annotations
from ..contracts.model.arma_garch import TRANSFORM_IDS as ARMA_GARCH_TRANSFORM_IDS
from collections.abc import Mapping
from copy import deepcopy
import math
from typing import Any
import numpy as np
import pandas as pd
from jsonschema import Draft202012Validator
from ..native_research import NATIVE_RESEARCH_OPERATIONS
from ..research_contracts import WorkflowCapabilityAdapterError, validate_statistical_option_shapes


def _validate_json_value(value: Any, *, path: str, depth: int = 0) -> None:
    if depth > 8:
        raise WorkflowCapabilityAdapterError(f"{path} is nested too deeply")
    if isinstance(value, Mapping):
        for key, item in value.items():
            if type(key) is not str or not key:
                raise WorkflowCapabilityAdapterError(f"{path} keys must be non-empty strings")
            _validate_json_value(item, path=f"{path}.{key}", depth=depth + 1)
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _validate_json_value(item, path=f"{path}[{index}]", depth=depth + 1)
        return
    if isinstance(value, np.generic):
        _validate_json_value(value.item(), path=path, depth=depth)
        return
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise WorkflowCapabilityAdapterError(f"{path} must contain finite numbers")
        return
    raise WorkflowCapabilityAdapterError(
        f"{path} cannot contain {type(value).__name__}; code, formula, path, and callback values are not accepted"
    )


def _validate_common_request(
    operation_id: str, request: Mapping[str, Any]
) -> dict[str, Any]:
    if not isinstance(request, Mapping):
        raise WorkflowCapabilityAdapterError(f"{operation_id} request must be an object")
    expected = {"operation_id", "input_mode", "column_bindings", "options"}
    unknown = sorted(set(request) - expected)
    if unknown:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} request contains unsupported field(s): {', '.join(unknown)}"
        )
    if request.get("operation_id") != operation_id:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} request operation_id must be {operation_id!r}"
        )
    if request.get("input_mode") != "frame":
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} input_mode must be 'frame'"
        )
    bindings = request.get("column_bindings")
    options = request.get("options")
    if not isinstance(bindings, Mapping):
        raise WorkflowCapabilityAdapterError(f"{operation_id} column_bindings must be an object")
    if not isinstance(options, Mapping):
        raise WorkflowCapabilityAdapterError(f"{operation_id} options must be an object")
    _validate_json_value(bindings, path=f"{operation_id}.column_bindings")
    _validate_json_value(options, path=f"{operation_id}.options")
    return {
        "operation_id": operation_id,
        "input_mode": "frame",
        "column_bindings": dict(bindings),
        "options": dict(options),
    }


def _binding_columns(
    bindings: Mapping[str, Any], key: str, *, operation_id: str, minimum: int = 1
) -> list[str]:
    value = bindings.get(key)
    if not isinstance(value, list) or len(value) < minimum:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} column_bindings.{key} must be a list of at least {minimum} column(s)"
        )
    if any(type(column) is not str or not column for column in value):
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} column_bindings.{key} must contain non-empty column names"
        )
    return list(value)


def _binding_column(bindings: Mapping[str, Any], key: str, *, operation_id: str) -> str:
    value = bindings.get(key)
    if type(value) is not str or not value:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} column_bindings.{key} must be a non-empty column name"
        )
    return value


def _with_role_columns(operation_id: str, columns: list[str], options: Mapping[str, Any]) -> list[str]:
    """A family run only by declared roles reads exactly the columns its roles name.

    test.proportions asked for each role column twice (option and column_bindings.columns); in the 3724e8b2
    round two proposals named group_column only as a role and were refused. Columns are still never
    inferred: these are the columns the caller wrote in its own role options.
    """

    from ..statistical_tests import TEST_FAMILIES

    family = TEST_FAMILIES[operation_id.removeprefix("test.")]
    if family.automatic:
        return columns
    named = family.request.role_columns(options)
    return list(dict.fromkeys([*columns, *named]))


def _validate_statistical_request(operation_id: str, request: Mapping[str, Any]) -> dict[str, Any]:
    normalized = _validate_common_request(operation_id, request)
    bindings = normalized["column_bindings"]
    columns = _binding_columns(bindings, "columns", operation_id=operation_id, minimum=2)
    _check_declared_fields(normalized, "column_bindings")
    options = normalized["options"]
    _check_declared_fields(normalized, "options")
    if operation_id in {"test.t_tests", "test.nonparametric"} and options.get("paired_columns"):
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} compares groups; paired_columns is read by test.evidence, which runs the paired "
            "t-test and the Wilcoxon signed-rank test. Use operation_id test.evidence with the same spec."
        )
    pairs = options.get("paired_columns")
    if (isinstance(pairs, (list, tuple)) and len(pairs) == 2
            and all(type(column) is str and column for column in pairs)):
        options = {**options, "paired_columns": [list(pairs)]}
    columns = _with_role_columns(operation_id, columns, options)
    validate_statistical_option_shapes(operation_id, columns, options)
    by_group = options.get("by_group")
    if by_group is not None and (type(by_group) is not str or not by_group or by_group in columns):
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} options.by_group must name one column that the test does not read"
        )
    return {**normalized, "column_bindings": {"columns": columns}, "options": options}


def preflight_statistical(frame: pd.DataFrame, request: Mapping[str, Any]) -> str | None:
    """Return any method refusal for diagnostics, raising only for invalid requests or inputs.

    A family without a preflight is checked when it runs; so is a step whose columns the frame lacks,
    which the column checks report.
    """

    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS
    from ..research_contracts import check_frame_size, validated_input
    from ..statistical_tests import TEST_FAMILIES, assess_test_inputs

    operation_id = str(request["operation_id"])
    family = TEST_FAMILIES.get(operation_id.removeprefix("test."))
    if family is None or family.preflight is None:
        return
    contract = WORKFLOW_STEP_SPEC_CONTRACTS.resolve(operation_id)
    check_frame_size(frame, operation_id)
    normalized = validated_input(contract.adapter, request, contract.revision)
    if group := normalized["options"].get("by_group"):
        from ..combinators.by_group import check_group_cardinality

        check_group_cardinality(frame, group)
        return None
    try:
        refusal = assess_test_inputs(frame, normalized)
    except ValueError as exc:
        raise WorkflowCapabilityAdapterError(f"{operation_id}: {exc}") from exc
    return refusal["reason"] if refusal else None


def preflight_unchecked_inputs(steps, checked, source, *, existing_only=False):
    """Inspect pending methods once, optionally diagnosing the subset of columns still available."""
    from ..contracts.common.errors import OperationValidationError
    from ..contracts.workflow.contracts import with_field_defaults
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS as registry
    from ..research_contracts import input_request
    from ..refusals import refuse

    frame = None
    for step in steps:
        if (not isinstance(step, dict) or not isinstance(step.get("spec"), dict)
                or "source" in step["spec"] or step.get("step_id") in checked):
            continue
        operation = step.get("operation_id")
        declaration = registry.get(operation)
        if declaration is None or (declaration.semantic_validator_key != "p7.pack"
                                   and declaration.capability_adapter != "statistical_test"):
            continue
        if frame is None:
            frame = source()
            if frame is None:
                return
        spec = with_field_defaults(declaration, step["spec"])
        request = input_request(operation, spec)
        if existing_only:
            bindings = request["column_bindings"]
            if not isinstance(bindings, dict) or any(isinstance(value, str) and value not in frame
                                                     for value in bindings.values()):
                continue
            request["column_bindings"] = {
                key: [col for col in value if col in frame] if isinstance(value, list) else value
                for key, value in bindings.items()
            }
        try:
            if declaration.capability_adapter == "statistical_test":
                reason = preflight_statistical(frame, request)
                if existing_only and reason:
                    raise ValueError(f"{operation}: {reason}")
            else:
                contract = registry.resolve(operation)
                contract.pack.preflight(frame, request, revision=contract.revision)
        except (ValueError, KeyError, TypeError) as exc:
            if existing_only:
                return f"step {step.get('step_id')} is refused too: {exc}"
            if not isinstance(exc, ValueError):
                raise
            raise refuse(OperationValidationError, f"workflow step {step.get('step_id')}: {exc}",
                         decide=f"Check the declared roles and options of {operation} against the selected data before approval.") from exc


def _validate_prediction_request(operation_id: str, request: Mapping[str, Any]) -> dict[str, Any]:
    normalized = _validate_common_request(operation_id, request)
    bindings = normalized["column_bindings"]
    outcome = _binding_column(bindings, "outcome", operation_id=operation_id)
    features = _binding_columns(bindings, "features", operation_id=operation_id, minimum=1)
    _check_declared_fields(normalized, "column_bindings")
    if outcome in features:
        raise WorkflowCapabilityAdapterError(f"{operation_id} outcome must not be a feature")
    options = normalized["options"]
    _check_declared_fields(normalized, "options")
    structure_kind = options.get("data_structure", "iid")
    group_column = options.get("group_column")
    if structure_kind == "grouped" and (type(group_column) is not str or not group_column):
        raise WorkflowCapabilityAdapterError(f"{operation_id} grouped data requires group_column")
    if structure_kind != "grouped" and group_column is not None:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} group_column is only valid for grouped data"
        )
    return {
        **normalized,
        "column_bindings": {"outcome": outcome, "features": features},
    }


def _validate_resample_request(operation_id: str, request: Mapping[str, Any]) -> dict[str, Any]:
    normalized = _validate_common_request(operation_id, request)
    bindings = normalized["column_bindings"]
    outcome = _binding_column(bindings, "outcome", operation_id=operation_id)
    features = _binding_columns(bindings, "features", operation_id=operation_id, minimum=1)
    _check_declared_fields(normalized, "column_bindings")
    _check_declared_fields(normalized, "options")
    if outcome in features:
        raise WorkflowCapabilityAdapterError(f"{operation_id} outcome must not be a feature")
    return {**normalized, "column_bindings": {"outcome": outcome, "features": features}}


def _validate_imputation_request(operation_id: str, request: Mapping[str, Any]) -> dict[str, Any]:
    normalized = _validate_common_request(operation_id, request)
    bindings = normalized["column_bindings"]
    columns = _binding_columns(bindings, "columns", operation_id=operation_id, minimum=2)
    _check_declared_fields(normalized, "column_bindings")
    options = normalized["options"]
    if "m" in options:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} prepares one completed dataset and takes no m; for pooled "
            "multiple-imputation estimates set multiple_imputations on model.genesis"
        )
    _check_declared_fields(normalized, "options")
    return {**normalized, "column_bindings": {"columns": columns}}


def _validate_model_request(operation_id: str, request: Mapping[str, Any]) -> dict[str, Any]:
    normalized = _validate_common_request(operation_id, request)
    bindings = normalized["column_bindings"]
    outcome = _binding_column(bindings, "outcome", operation_id=operation_id)
    features = _binding_columns(bindings, "features", operation_id=operation_id, minimum=1)
    _check_declared_fields(normalized, "column_bindings")
    if outcome in features:
        raise WorkflowCapabilityAdapterError(f"{operation_id} outcome must not be a feature")
    _check_declared_fields(normalized, "options")
    return {**normalized, "column_bindings": {"outcome": outcome, "features": features}}


def _validate_time_series_request(operation_id: str, request: Mapping[str, Any]) -> dict[str, Any]:
    normalized = _validate_common_request(operation_id, request)
    bindings = normalized["column_bindings"]
    time_column = _binding_column(bindings, "time", operation_id=operation_id)
    value_column = _binding_column(bindings, "value", operation_id=operation_id)
    if time_column == value_column:
        raise WorkflowCapabilityAdapterError(f"{operation_id} time and value columns must differ")
    _check_declared_fields(normalized, "column_bindings")
    options = normalized["options"]
    protected = {
        "pack_id",
        "contract_version",
        "dataset_ref",
        "time_column",
        "value_column",
    }
    overrides = sorted(set(options) & protected)
    if overrides:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} options cannot override server-owned binding field(s): "
            + ", ".join(overrides)
        )
    _check_declared_fields(normalized, "options", noun="option")
    if "time_index_semantics" not in options:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} requires an explicit time_index_semantics; the adapter will not infer calendar meaning"
        )
    return {**normalized, "column_bindings": {"time": time_column, "value": value_column}}


def _validate_network_request(operation_id: str, request: Mapping[str, Any]) -> dict[str, Any]:
    from .network_capability import validate_network_request

    return validate_network_request(operation_id, request, _validate_common_request, WorkflowCapabilityAdapterError)


def _validate_native_research(operation_id: str, request: Mapping[str, Any]) -> dict[str, Any]:
    normalized = _validate_common_request(operation_id, request)
    declaration = NATIVE_RESEARCH_OPERATIONS[operation_id]
    error = next(Draft202012Validator(declaration.schema()).iter_errors(normalized), None)
    if error is not None:
        field = ".".join(map(str, error.absolute_path))
        raise WorkflowCapabilityAdapterError(f"{operation_id} {field}: {error.message}")
    for name, value in normalized["options"].items():
        if declaration.options[name].get("type") == "integer" and type(value) is not int:
            raise WorkflowCapabilityAdapterError(f"{operation_id} options.{name} must be an integer")
    bindings = normalized["column_bindings"]
    if operation_id.startswith("prediction.") and operation_id != "prediction.native_forest_apply":
        if bindings["outcome"] in bindings["predictors"] or bindings["outcome"] == bindings.get("time_col"):
            raise WorkflowCapabilityAdapterError(f"{operation_id} outcome cannot be a predictor or time column")
    else:
        source_roles = bindings
        if operation_id == "time_series.native_var":
            from ..native_var import validate_granger_roles

            validate_granger_roles(bindings["series_columns"], bindings.get("granger_effect"), bindings.get("granger_excluded"))
            source_roles = {key: bindings[key] for key in ("time_col", "series_columns")}
        columns = [column for value in source_roles.values() for column in ([value] if isinstance(value, str) else value)]
        if len(set(columns)) != len(columns):
            raise WorkflowCapabilityAdapterError(f"{operation_id} column roles must be distinct")
    if operation_id in ("quant.replay", "quant.replay_tail_risk") and len(bindings["return_columns"]) != len(bindings["weight_columns"]):
        raise WorkflowCapabilityAdapterError(f"{operation_id} requires one return and one target weight per asset")
    if operation_id == "prediction.native_forest_apply":
        from ..native_prediction_apply import CLASSIFICATION_OPERATION, apply_output_columns
        from ..native_research import native_result_operation

        classification = native_result_operation(normalized["options"]["model_artifact_id"]) == CLASSIFICATION_OPERATION
        apply_output_columns(normalized["options"], classification=classification)
    normalized["options"] = {
        **{name: field["default"] for name, field in declaration.options.items() if "default" in field},
        **normalized["options"],
    }
    if operation_id == "prediction.native_forest_apply" and not classification:
        normalized["options"].pop("probability_column")
    return normalized


def _string_schema() -> dict[str, Any]:
    return {"type": "string", "minLength": 1}


def _columns_schema(*, minimum: int) -> dict[str, Any]:
    return {
        "type": "array",
        "items": _string_schema(),
        "minItems": minimum,
    }


def _object_schema(
    properties: Mapping[str, Any], *, required: tuple[str, ...] = ()
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(required),
        "additionalProperties": False,
    }


def _request_schema(
    bindings: Mapping[str, Any],
    *,
    required_bindings: tuple[str, ...],
    options: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["operation_id", "input_mode", "column_bindings", "options"],
        "properties": {
            "operation_id": {"type": "string", "minLength": 1},
            "input_mode": {"const": "frame"},
            "column_bindings": _object_schema(bindings, required=required_bindings),
            "options": _object_schema(options),
        },
        "additionalProperties": False,
    }


_ADAPTER_REQUEST_SCHEMAS: dict[str, dict[str, Any]] = {
    "statistical_test": _request_schema(
        {"columns": _columns_schema(minimum=2)},
        required_bindings=("columns",),
        options={},
    ),
    "prediction_model": _request_schema(
        {"outcome": _string_schema(), "features": _columns_schema(minimum=1)},
        required_bindings=("outcome", "features"),
        options={
            "random_seed": {"type": "integer", "minimum": 0},
            "cv_folds": {"type": "integer", "minimum": 2, "maximum": 10},
            "final_holdout_fraction": {"type": "number", "minimum": 0.05, "maximum": 0.5},
            "shuffle": {"type": "boolean"},
            "data_structure": {"type": "string", "enum": ["iid", "grouped"]},
            "group_column": _string_schema(),
            "imputation_method": _string_schema(),
            "imputation_max_iter": {"type": "integer", "minimum": 1},
            "imputation_max_missing_rate": {"type": "number", "minimum": 0, "maximum": 1},
        },
    ),
    "resampling": _request_schema(
        {"outcome": _string_schema(), "features": _columns_schema(minimum=1)},
        required_bindings=("outcome", "features"),
        options={"random_seed": {"type": "integer", "minimum": 0}},
    ),
    "imputation": _request_schema(
        {"columns": _columns_schema(minimum=2)},
        required_bindings=("columns",),
        options={
            "max_iter": {"type": "integer", "minimum": 1, "maximum": 100},
            "random_seed": {"type": "integer", "minimum": 0},
            "max_missing_rate": {"type": "number", "exclusiveMinimum": 0, "maximum": 1},
        },
    ),
    "auto_model": _request_schema(
        {"outcome": _string_schema(), "features": _columns_schema(minimum=1)},
        required_bindings=("outcome", "features"),
        options={},
    ),
    "ets": _request_schema(
        {"time": _string_schema(), "value": _string_schema()},
        required_bindings=("time", "value"),
        options={
            "error": _string_schema(),
            "trend": _string_schema(),
            "seasonal": {"type": "string", "nullable": True},
            "seasonal_periods": {"type": "integer", "minimum": 2},
            "damped_trend": {"type": "boolean"},
            "time_index_semantics": {
                "type": "string",
                "enum": [
                    "regular_calendar",
                    "business_or_trading_observations",
                    "observation_order",
                ],
            },
        },
    ),
    "arma_garch": _request_schema(
        {"time": _string_schema(), "value": _string_schema()},
        required_bindings=("time", "value"),
        options={
            "time_index_semantics": {
                "type": "string",
                "enum": [
                    "regular_calendar",
                    "business_or_trading_observations",
                    "observation_order",
                ],
            },
            "transform": {"type": "string", "enum": list(ARMA_GARCH_TRANSFORM_IDS)},
            "transform_confirmed": {"type": "boolean"},
            "analysis_goal": {"type": "string", "enum": ["balanced", "forecast", "parsimony", "replication"]},
            "selection_mode": {"type": "string", "enum": ["auto", "manual"]},
            "arma": {"type": "object"},
            "variance": {"type": "object"},
            "estimation_strategy": {"type": "string", "enum": ["auto", "sequential", "joint"]},
            "innovation_distribution": {"type": "string", "enum": ["normal", "student_t"]},
            "missing_value_policy": {"type": "string", "enum": ["block", "drop_missing_confirmed"]},
            "validation": {"type": "object"},
            "forecast": {"type": "object"},
            "random_seed": {"type": "integer", "minimum": 0},
        },
    ),
}


def _statistical_request(operation_id):
    from ..statistical_tests import TEST_FAMILIES
    return TEST_FAMILIES[operation_id.removeprefix("test.")].request


_BY_GROUP_OPTION = {
    "type": "string", "minLength": 1,
    "description": ("Column whose groups each get this test separately (a missing value is a group; at most 50 "
                    "groups); p-values are also adjusted across groups. Not a test of a difference between groups."),
}


def _statistical_option_schemas(operation_id: str | None) -> dict[str, Any]:
    from ..combinators.by_group import BY_GROUP_OPEN
    from ..statistical_test_requests import DEFAULT_TEST_PARAMETERS, StatisticalTestRequest

    declaration = _statistical_request(operation_id) if operation_id else StatisticalTestRequest(DEFAULT_TEST_PARAMETERS)
    schemas = declaration.option_schemas
    if operation_id in BY_GROUP_OPEN:
        schemas["by_group"] = deepcopy(_BY_GROUP_OPTION)
    return schemas


def _check_declared_fields(request: Mapping[str, Any], field: str, *, noun: str = "field") -> None:
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    operation_id = request["operation_id"]
    step = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation_id)
    if step is None or not step.capability_adapter:
        raise WorkflowCapabilityAdapterError(f"{operation_id} has no declared request schema")
    adapter = step.capability_adapter
    try:
        if adapter == "statistical_test" and field == "options":
            allowed = _statistical_option_schemas(operation_id)
        else:
            allowed = _ADAPTER_REQUEST_SCHEMAS[adapter]["properties"][field]["properties"]
    except (KeyError, TypeError) as exc:
        raise WorkflowCapabilityAdapterError(f"{operation_id} has no declared {field} schema") from exc
    if not isinstance(allowed, Mapping):
        raise WorkflowCapabilityAdapterError(f"{operation_id} declared {field} schema is not an object")
    unknown = sorted(name for name in request[field] if name not in allowed)
    if unknown:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} {field} contains unsupported {noun}(s): {', '.join(unknown)}"
        )


def has_adapter_schema(adapter_key: str) -> bool:
    return adapter_key in _ADAPTER_REQUEST_SCHEMAS or adapter_key in {"network", "native_research"}


def workflow_capability_request_schema(adapter_key: str, *, operation_id: str | None = None) -> dict[str, Any]:
    """Return the adapter declaration used by Agent and workflow schemas."""

    if adapter_key == "network":
        from .network_capability import REQUEST_SCHEMA

        return deepcopy(REQUEST_SCHEMA)
    if adapter_key == "native_research":
        return NATIVE_RESEARCH_OPERATIONS[operation_id].schema()
    try:
        schema = deepcopy(_ADAPTER_REQUEST_SCHEMAS[adapter_key])
        if adapter_key == "statistical_test":
            schema["properties"]["options"]["properties"] = _statistical_option_schemas(operation_id)
        return schema
    except KeyError as exc:
        raise KeyError(f"unknown workflow capability adapter schema: {adapter_key}") from exc
