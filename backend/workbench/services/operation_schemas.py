"""Operation proposal schemas and validators: workflow steps, model rerun/genesis/custom, metadata edit, graph fork, casts and code execution."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from ..contracts.common.errors import OperationValidationError
from ..contracts.common import closed_object
from ..contracts.workflow.contracts import HEAD_FIELDS as _HEAD, proposal_schema, reference_schema
from .operation_definitions import OperationDefinition
from ..refusals import refuse


_DATASET = ("dataset_source_id",)
_NODE = ("run_id", "node_ref", "node_hash", "forest_node_key")
_FORK = (*_NODE, "source_session_entry_id")
_CODE = ("run_id", "node_ref", "artifact_id", "code")
_STEP = ("run_id", "node_ref", "artifact_id", "workflow_id", "step_id")
_CONTEXT = tuple(key for key in _HEAD if key != "active_head_run_id")
_FORK_LIMIT = 1_000


def _invalid(field, message, action):
    return refuse(OperationValidationError, message, field=field, decide=action)


def _require(operation, section, values, fields, *, text=False):
    def missing(value):
        if text:
            return not isinstance(value, str) or not value.strip()
        return not value

    absent = sorted(key for key in fields if missing(values.get(key)))
    if absent:
        action = ("Specify the missing values in the reviewed changes." if section == "changes" else
                  "Refresh the selected source and review its current identifiers and fingerprint.")
        raise _invalid(f"{section}.{absent[0]}", f"{operation} {section} missing: " + ", ".join(absent), action)


def _require_changes(operation, changes):
    if not isinstance(changes, dict) or not changes:
        raise _invalid("changes", f"{operation} changes must not be empty", "Specify the changes to review.")


def _closed_changes(operation, changes, allowed):
    unknown = set(changes) - set(allowed)
    if unknown:
        raise refuse(OperationValidationError,
                     f"{operation} changes contain unknown field(s): " + ", ".join(sorted(unknown)),
                     field="changes", choices=sorted(allowed))


def _workflow_step_operation_definition(operation_id, contract) -> OperationDefinition:
    """Project only the requested workflow step into its executable definition."""
    spec_schema = contract.to_schema()
    return OperationDefinition(
        operation_id=operation_id,
        operation_version="v1",
        effect_level=contract.effect_level,
        scope_requirements=contract.scope_requirements,
        scope=contract.scope,
        risk_level=contract.risk_level,
        confirmation_policy=contract.confirmation_policy,
        proposal_schema=_workflow_step_schema(
            operation_id,
            changes=deepcopy(spec_schema["properties"]),
            required_changes=spec_schema["required"],
        ),
        editable_schema=spec_schema,
        contract_owner="operation_registry",
        executor_key=contract.dispatcher_key,
        reconciler_key=contract.reconciler_key or contract.dispatcher_key,
        diff_builder_key=contract.diff_builder_key or "",
        verification_builder_key=contract.verification_builder_key or "",
        ui_description=contract.ui_description,
        example_prompts=contract.example_prompts,
        natural_language_enabled=contract.natural_language_enabled,
        validator=_validate_workflow_step,
    )


def _workflow_step_schema(
    operation_id: str,
    *,
    changes: dict[str, Any],
    required_changes: list[str],
) -> dict[str, Any]:
    return proposal_schema(
        operation={"const": operation_id}, version={"const": "v1"}, require_version=True,
        target=reference_schema(_STEP),
        preconditions=closed_object({
            "source_fingerprint": {"type": "string", "minLength": 1},
            "dependency_fingerprints": {"type": "array", "items": {"type": "string"}},
        }),
        changes=closed_object(changes, required=required_changes),
    )


def _validate_workflow_step(
    target: dict[str, Any],
    preconditions: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    _require("workflow step", "target", target, _STEP)
    if not preconditions.get("source_fingerprint"):
        raise _invalid("preconditions.source_fingerprint", "workflow step source_fingerprint is required",
                       "Compile the workflow again from its registered source.")
    if not isinstance(preconditions.get("dependency_fingerprints"), list):
        raise _invalid("preconditions.dependency_fingerprints", "workflow step dependency_fingerprints must be a list",
                       "Recompile using the current dependency receipts.")
    _require_changes("workflow step", changes)


def _proposal_schema(
    *,
    target_required: list[str],
    changes: dict[str, Any],
    target_properties: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one operation's proposal schema.

    Target fields default to strings because most references are ids, but any
    field whose shape is richer (an array of casts, an enum) must declare it via
    ``target_properties`` — a mistyped field here is unsatisfiable, and the
    model has no way to tell that from its own mistake.
    """

    properties = {key: {"type": "string"} for key in target_required}
    properties.update(target_properties or {})
    return proposal_schema(
        operation={"type": "string"}, version={"type": "string"},
        target=closed_object(properties, required=target_required),
        preconditions={
            "type": "object", "required": list(_HEAD),
            "properties": {key: {"type": "string"} for key in _HEAD},
            "additionalProperties": True,
        },
        changes=changes,
    )


def _label_fields():
    return {
        "type": "object",
        "description": (
            "Column metadata. `measurement_level` maps column names to one of "
            "nominal / ordinal / scale / count and changes how a column that is "
            "already in the model is treated (for example an ordinal outcome "
            "routes to ordinal logit). It never adds a column to the model: to "
            "add a regressor, propose a model step with it in predictors or "
            "categorical. `variable_labels` and `value_labels` change how "
            "columns and their values are displayed in tables and answers. "
            "`user_missing_values` declares codes (e.g. -99, or a {low, high} "
            "range) that mean no valid answer; they become missing before any "
            "model runs, which changes the estimation sample. Declare every "
            "column in one proposal rather than one at a time. Only columns "
            "present in the data may be named."
        ),
        "properties": {
            "measurement_level": {
                "type": "object",
                "additionalProperties": {
                    "type": "string",
                    "enum": ["nominal", "ordinal", "scale", "count", "unspecified"],
                },
            },
            "variable_labels": {
                "type": "object",
                "additionalProperties": {"type": "string", "minLength": 1},
            },
            "value_labels": {
                "type": "object",
                "description": "Column -> {stored value as string -> label}.",
                "additionalProperties": {
                    "type": "object",
                    "additionalProperties": {"type": "string", "minLength": 1},
                },
            },
            "user_missing_values": {
                "type": "object",
                "description": "Column -> list of codes; a code is a number, a string, or {low, high}.",
                "additionalProperties": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "anyOf": [
                            {"type": "number"},
                            {"type": "string", "minLength": 1},
                            closed_object({"low": {"type": "number"}, "high": {"type": "number"}}),
                        ]
                    },
                },
            },
        },
    }


def _model_rerun_change_branch() -> dict[str, Any]:
    """The normal rerun patch, as the *model* is shown it.

    Built from the same declaration as the validator. These are two different
    schemas -- `editable_schema` describes the operation, `proposal_schema` is
    what reaches the language model -- and aligning only one of them yields a
    tool contract that forbids a field the validator would have accepted, so the
    model cannot emit it at all.
    """
    from ..survey.fields import DESIGN_FIELD_SPECS

    properties: dict[str, Any] = {
        "model_options": {"type": "object"},
        "labels": _label_fields(),
        "model_type": {
            "type": "string",
            "description": (
                "Switch the model family. This changes what the analysis means, "
                "not just how it is estimated. Read the legal values and "
                "family_switch_requirements from inspect_operation_contract first. "
                "Required fields may be retained from the source; to set bindings "
                "outside this patch use a model step inside operation.multi_step."
            ),
        },
    }
    for field_name in model_rerun_change_fields():
        if field_name.endswith("_weight"):
            properties[field_name] = {
                "type": "string",
                "description": f"Column holding the {field_name.removesuffix('_weight')} weight.",
            }
    for spec in DESIGN_FIELD_SPECS:
        entry: dict[str, Any] = {
            "type": "array" if spec["kind"] == "columns" else "string",
            "description": spec["label"],
        }
        if spec["kind"] == "columns":
            entry["items"] = {"type": "string"}
        if spec.get("options"):
            entry["enum"] = list(spec["options"])
        properties[spec["key"]] = entry
    return {
        "type": "object",
        "description": (
            "The normal v1 rerun patch. Use one-level model_options only; do not "
            "use an old/new field-diff wrapper. The survey_* fields declare a "
            "complex sampling design: setting them re-runs the model with "
            "design-based standard errors, and they require a sampling weight."
        ),
        "properties": properties,
        "additionalProperties": False,
    }


def _model_rerun_proposal_schema() -> dict[str, Any]:
    return _proposal_schema(
        target_required=list(_NODE),
        changes={
            "oneOf": [
                _model_rerun_change_branch(),
                {
                    "type": "object",
                    "description": (
                        "Legacy Analysis Loop compatibility patch. This is valid only "
                        "when preconditions.analysis_loop is present."
                    ),
                    "properties": {
                        "covariance": {"type": ["string", "object"]},
                        "entity_col": {"type": ["string", "object"]},
                    },
                    "additionalProperties": False,
                    "minProperties": 1,
                },
            ],
        },
    )


def _metadata_edit_proposal_schema() -> dict[str, Any]:
    labels = _label_fields()
    labels["minProperties"] = 1
    return _proposal_schema(
        target_required=list(_NODE),
        changes={
            "type": "object",
            "description": (
                "Only `labels`: declare metadata for any column (inside or outside "
                "the model). To add or remove model variables use a model step in operation.multi_step."
            ),
            "required": ["labels"],
            "properties": {"labels": labels},
            "additionalProperties": False,
        },
    )


def _validate_metadata_edit(
    target: dict[str, Any],
    preconditions: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    if set(changes) != {"labels"} or not isinstance(changes.get("labels"), dict) or not changes["labels"]:
        raise _invalid("changes.labels", "metadata.edit changes must be exactly a non-empty labels object",
                       "Specify the variable labels to change, with no other edits.")
    _validate_model_rerun(target, preconditions, changes)


def _model_genesis_proposal_schema() -> dict[str, Any]:
    schema = _proposal_schema(
        target_required=list(_DATASET),
        changes={
            "type": "object",
            "properties": {
                "table_params": {"type": "object"},
                "model_params": {"type": "object"},
                "model_options": {"type": "object"},
            },
            "additionalProperties": False,
        },
    )
    preconditions = schema["properties"]["preconditions"]
    preconditions["required"] = list(_CONTEXT)
    return schema


def _graph_fork_proposal_schema() -> dict[str, Any]:
    return _proposal_schema(
        target_required=list(_FORK),
        changes={
            "type": "object",
            "properties": {
                "reason": {"type": "string", "maxLength": _FORK_LIMIT},
            },
            "additionalProperties": False,
        },
    )


def _cast_fields(batch):
    from typing import get_args
    from ..data_operations import DataCastTarget

    fields = {"column": {"type": "string"}, "target_dtype": {"type": "string", "enum": list(get_args(DataCastTarget))}}
    if not batch:
        return fields
    item = closed_object(fields)
    return {"casts": {"type": "array", "minItems": 1, "items": item}}


def _cast_editable_schema(*, batch):
    return {"type": "object", "properties": _cast_fields(batch), "additionalProperties": False}


def _cast_proposal_schema(*, batch):
    from typing import get_args
    from ..data_operations import DataCastOutputFormat

    changes = _cast_editable_schema(batch=batch)
    properties = changes["properties"]
    required = list(properties)
    if batch:
        properties["output_format"] = {"type": "string", "enum": list(get_args(DataCastOutputFormat))}
    return _proposal_schema(target_required=["run_id", "node_ref", "artifact_id", *required],
                            target_properties=deepcopy(properties) if batch else None,
                            changes=closed_object(properties, required=required))


def _code_execute_proposal_schema() -> dict[str, Any]:
    from ..code_execution import ALLOWED_LANGUAGES, ALLOWED_OUTPUT_FORMATS, MAX_CODE_CHARS

    fields = {
        "code": {"type": "string", "minLength": 1, "maxLength": MAX_CODE_CHARS},
        "language": {"type": "string", "enum": sorted(ALLOWED_LANGUAGES)},
        "output_format": {"type": "string", "enum": sorted(ALLOWED_OUTPUT_FORMATS)},
    }
    return _proposal_schema(
        target_required=list(_CODE), target_properties=deepcopy(fields),
        changes=closed_object(fields, required=["code"]),
    )


def _validate_code_execute(
    target: dict[str, Any],
    preconditions: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    from ..code_execution import ALLOWED_LANGUAGES, ALLOWED_OUTPUT_FORMATS, MAX_CODE_CHARS

    _require("code.execute", "target", target, _CODE)
    code = target.get("code")
    if not isinstance(code, str) or not code.strip():
        raise _invalid("target.code", "code.execute code must be a non-empty string", "Supply the exact code for review.")
    if len(code) > MAX_CODE_CHARS:
        raise _invalid("target.code", "code.execute code is too long", f"Limit the code to {MAX_CODE_CHARS} characters.")
    language = target.get("language", "python")
    output_format = target.get("output_format", "csv")
    for key, value, choices in (("language", language, ALLOWED_LANGUAGES), ("output_format", output_format, ALLOWED_OUTPUT_FORMATS)):
        if not isinstance(value, str) or value not in choices:
            raise refuse(OperationValidationError, f"code.execute {key} is unsupported",
                         field="target." + key, choices=sorted(choices))
    _require("code.execute", "preconditions", preconditions, _HEAD)
    for key, value, default in (("code", code, None), ("language", language, "python"), ("output_format", output_format, "csv")):
        if changes.get(key, default) != value:
            message = "changes must match target code" if key == "code" else f"changes {key} must match target"
            raise _invalid("changes." + key, "code.execute " + message, "Resubmit the reviewed code and output settings together.")


def _validate_cast(operation_id, target, preconditions, changes):
    from ..data_operations.specs import cast_spec
    from ..research_contracts import same_request

    try:
        spec = cast_spec(operation_id, target)
    except (TypeError, ValueError) as exc:
        raise _invalid("target", f"{operation_id} {exc}", "Select the source columns and their declared cast types.") from exc
    _require(operation_id, "preconditions", preconditions, _HEAD, text=True)
    expected = spec.changes()
    actual = {"output_format": "csv", **changes} if "output_format" in expected else changes
    if not same_request(actual, expected):
        raise _invalid("changes", f"{operation_id} changes must match target", "Review the cast against the same source.")


def _validate_data_column_cast(target, preconditions, changes):
    _validate_cast("data.column.cast", target, preconditions, changes)


def _validate_data_columns_cast(target, preconditions, changes):
    _validate_cast("data.columns.cast", target, preconditions, changes)


def model_rerun_change_fields() -> tuple[str, ...]:
    """Top-level fields a `model.rerun` proposal may carry.

    Declared in one place because the operation's `editable_schema` and its
    validator both consume it: a schema that advertises a field the validator
    rejects teaches an Agent to emit proposals that always fail, and reads as
    authoritative while doing so.

    The survey design fields are flat rather than nested under one object
    because `op_overrides` merges straight into the run form, where they are
    flat -- a nested shape would need a translation step whose only job would be
    to undo the nesting.
    """
    from ..survey.fields import DESIGN_FIELDS
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS

    weights = {
        f"{kind}_weight"
        for contract in MODEL_FAMILY_CONTRACTS.values()
        for kind in contract.allows_weights
    }
    return ("model_type", "model_options", "labels", *sorted(weights), *DESIGN_FIELDS)


def _model_rerun_editable_schema() -> dict[str, Any]:
    properties: dict[str, Any] = {
        "model_options": {
            "type": "object",
            "description": (
                "A one-level model-options patch, not an old/new field-diff wrapper."
            ),
        },
    }
    for field_name in model_rerun_change_fields():
        properties.setdefault(
            field_name,
            {
                "description": (
                    "Complex survey design declaration; changing it re-runs the model "
                    "with design-based variance."
                ),
            },
        )
    return {
        "type": "object",
        "description": "Field-level model rerun changes.",
        "properties": properties,
        "additionalProperties": True,
    }


def _validate_model_rerun(
    target: dict[str, Any],
    preconditions: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    _require("model.rerun", "target", target, _NODE)
    _require("model.rerun", "preconditions", preconditions, _HEAD)
    _require_changes("model.rerun", changes)
    allowed = model_rerun_change_fields()
    if isinstance(preconditions.get("analysis_loop"), dict):
        allowed = ("covariance", "entity_col")
    elif preconditions.get("owner_resolution") == "active_head_contains_node" and set(changes).difference(allowed):
        from ..lineage.op_contract import RerunCatalog

        editable = {param["key"] for entry in RerunCatalog().models.values() for param in entry.get("params", ())}
        allowed += tuple(sorted(editable.difference(allowed)))
    unknown = set(changes) - set(allowed)
    if unknown:
        raise refuse(OperationValidationError,
            "model.rerun changes contain unknown field(s): "
            + ", ".join(sorted(unknown))
            + ". It takes: " + ", ".join(allowed)
            + (". A fit with another covariance is a new model step with spec.covariance in operation.multi_step"
               if "covariance" in unknown else ""),
            field="changes", choices=list(allowed),
        )
    if "model_options" in changes:
        model_options = changes["model_options"]
        if not isinstance(model_options, dict):
            raise _invalid("changes.model_options", "model.rerun model_options must be an object",
                       "Provide a map of option names to reviewed values.")


def _validate_model_genesis(
    target: dict[str, Any],
    preconditions: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    if not target.get("dataset_source_id"):
        raise _invalid("target.dataset_source_id", "model.genesis target requires dataset_source_id",
                       "Select a registered dataset before composing a model.")
    _require("model.genesis", "preconditions", preconditions, _CONTEXT)
    _require_changes("model.genesis", changes)
    _closed_changes("model.genesis", changes, {"table_params", "model_params", "model_options"})
    for key, value in changes.items():
        if not isinstance(value, dict):
            raise _invalid(f"changes.{key}", f"model.genesis {key} must be an object",
                       "Specify the declared fields and values for this section.")


def _model_custom_proposal_schema(contract_schema: dict[str, Any]) -> dict[str, Any]:
    changes = dict(contract_schema)
    properties: dict[str, Any] = {}
    for name, schema in contract_schema["properties"].items():
        normalized = dict(schema)
        if normalized.get("type") == "string":
            normalized["minLength"] = 1
        elif normalized.get("type") == "array":
            normalized["items"] = {"type": "string", "minLength": 1}
        properties[name] = normalized
    changes["properties"] = properties
    schema = _proposal_schema(target_required=[], changes=changes, target_properties={
        key: {"type": "string", "minLength": 1, "pattern": r"\S"} for key in (*_DATASET, *_NODE)
    })
    fields = schema["properties"]
    fields["target"]["oneOf"] = [
        {"required": list(keys), "maxProperties": len(keys)} for keys in (_DATASET, _NODE)
    ]
    fields["preconditions"]["required"] = list(_CONTEXT)
    schema["if"] = {"properties": {"target": {"required": list(_NODE)}}}
    schema["then"] = {"properties": {"preconditions": {"required": list(_HEAD)}}}
    return schema


def _validate_model_custom(
    target: dict[str, Any],
    preconditions: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    fields = next((keys for keys in (_DATASET, _NODE) if set(target) == set(keys)), None)
    if fields is None:
        raise _invalid("target", "model.custom target must identify exactly one dataset source or run model node",
                       "Choose the dataset or the run model node, exclusively.")
    _require("model.custom", "target", target, fields, text=True)
    _require("model.custom", "preconditions", preconditions, _HEAD if fields == _NODE else _CONTEXT, text=True)
    _require_changes("model.custom", changes)
    required = {"capability_ref", "binding_ref", "operation"}
    _require("model.custom", "changes", changes, required)
    _closed_changes("model.custom", changes, required | {"input_handle", "parameters", "consumer_slots", "expected_artifacts"})
    for key in required | {"input_handle"}:
        if key in changes and (not isinstance(changes[key], str) or not changes[key]):
            raise _invalid(f"changes.{key}", f"model.custom {key} must be a non-empty string",
                       "Choose a non-empty identifier from the capability declaration.")
    if "parameters" in changes and not isinstance(changes["parameters"], dict):
        raise _invalid("changes.parameters", "model.custom parameters must be an object",
                       "Provide the declared parameter names and values.")
    if "consumer_slots" in changes:
        slots = changes["consumer_slots"]
        if (
            not isinstance(slots, list)
            or not slots
            or any(not isinstance(item, str) or not item for item in slots)
            or len(set(slots)) != len(slots)
        ):
            raise _invalid("changes.consumer_slots", "model.custom consumer_slots must be unique non-empty strings",
                       "List each declared consumer slot once.")
    if "expected_artifacts" in changes:
        artifacts = changes["expected_artifacts"]
        if not isinstance(artifacts, list) or any(
            not isinstance(item, str) or not item for item in artifacts
        ):
            raise _invalid("changes.expected_artifacts", "model.custom expected_artifacts must be strings",
                       "List the artifact names from the capability declaration.")


def _validate_graph_fork(
    target: dict[str, Any],
    preconditions: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    _require("graph.fork", "target", target, _FORK)
    _require("graph.fork", "preconditions", preconditions, _HEAD)
    if set(changes) - {"reason"}:
        raise _invalid("changes", "graph.fork changes only allow reason",
                       "Limit changes to the reason for the new branch.")
    reason = changes.get("reason")
    if reason is not None and (not isinstance(reason, str) or len(reason) > _FORK_LIMIT):
        raise _invalid("changes.reason", "graph.fork reason must be a bounded string",
                       f"Use at most {_FORK_LIMIT} characters to explain the branch.")
