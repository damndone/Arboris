"""Workflow declaration types and closed composition constants."""
from __future__ import annotations

import re
from copy import deepcopy
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ..common import closed_object
from ...statistical_exploration_spec import REPORTED_PERCENTILES as _REPORTED_PERCENTILES

CAPABILITY_KINDS = frozenset(
    {
        "model_family",
        "selector",
        "data_operation",
        "statistical_test",
        "prediction_model",
        "data_preparation",
        "pack",
        "network_analysis",
    }
)

WORKFLOW_OPERATION_ID = "operation.multi_step"
WORKFLOW_OPERATION_VERSION = "v1"
WORKFLOW_TEMPLATE = "agent-composed-v1"
_STEP_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
SUPPORTED_STEP_OUTPUTS = frozenset({"produced_dataset"})
GENESIS_RUN_LEVEL_FIELDS = ("multiple_imputations", "by_group", "estimation_engine")
NOTEBOOK_GENESIS_MODEL_PARAMS = frozenset({
    "model_type", "y", "x", "focal_x", "covariance", "model_options",
    "entity_col", "time_col", "cohort_col", "treatment_path_col", *GENESIS_RUN_LEVEL_FIELDS,
})


HEAD_FIELDS = ("context_version", "context_fingerprint", "active_head_run_id", "owner_resolution")


def proposal_schema(*, operation, version, target, preconditions, changes, require_version=False):
    """Publish independent proposal fields while preserving the version policy of each entry."""
    properties = {
        "operation_id": operation,
        "operation_version": version,
        "target": target,
        "preconditions": preconditions,
        "changes": changes,
        **{name: {"type": "array", "items": {"type": "string"}}
           for name in ("evidence_refs", "expected_effect", "risks")},
    }
    required = [key for key in properties if require_version or key != "operation_version"]
    return closed_object(properties, required=required)


def reference_schema(names):
    return closed_object({key: {"type": "string", "minLength": 1} for key in names})


def proposed_model_params(changes: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve legacy and nested options without letting either overwrite another selection."""
    from ...model_options import ModelOptionsError, canonical_options_hash

    raw = changes.get("model_params")
    if not isinstance(raw, Mapping):
        raise ValueError("model.genesis model_params must be an object")
    params = dict(raw)
    if "model_options" in changes:
        outer = changes["model_options"]
        inner = params.get("model_options")
        if not isinstance(outer, Mapping):
            raise ModelOptionsError("MODEL_OPTIONS_NOT_OBJECT", "model_options must be an object.")
        if inner is not None and canonical_options_hash(inner) != canonical_options_hash(outer):
            raise ModelOptionsError("MODEL_OPTIONS_CONFLICT", "MODEL_OPTIONS_CONFLICT: submit one set of model options.")
        params["model_options"] = dict(outer)
    from ..model.ols import OLS_MODEL_TYPE

    options = params.get("model_options")
    if params.get("model_type") == OLS_MODEL_TYPE and isinstance(options, Mapping) and "cluster" in options:
        cluster = options["cluster"]
        if not isinstance(cluster, str) or not cluster.strip() or params.get("entity_col", cluster) != cluster:
            raise ModelOptionsError("MODEL_OPTIONS_CONFLICT", "Name one cluster column in entity_col.")
        params["entity_col"] = cluster
        params["model_options"] = {k: v for k, v in options.items() if k != "cluster"}
    return params


@dataclass(frozen=True)
class StepSpecContract:
    """What one composable step accepts, in one declarative place.

    This is the single source for three consumers that used to drift apart:
    the validator's allowed-field set, the error text an agent reads after a
    rejection, and the vocabulary ``inspect_operation_contract`` publishes
    *before* a plan is written. Adding a step operation means adding one entry
    here; nothing else has to be remembered.

    ``field_defaults`` is derived, not declared: a required object field whose declared schema accepts {}
    carries no choice when empty, so it defaults to {} and is published as optional. The validator fills it
    in before any semantic validator, column extractor or dispatcher reads the spec.
    """

    summary: str
    fields: Mapping[str, str]
    required: tuple[str, ...] = ()
    field_types: Mapping[str, str] = field(default_factory=dict)
    semantic_validator_key: str | None = None
    capability_adapter: str | None = None
    reference_resolver_key: str | None = None
    column_extractor_key: str | None = None
    risk_class: str = "low"
    confirmation_policy: str = "proposal_confirmation"
    output_schema_ref: str | None = None
    dispatcher_key: str | None = None
    effect_level: str = "mutation"
    scope_requirements: tuple[str, ...] = ("chain", "active_head")
    scope: str = "workflow step"
    risk_level: str = "mutating"
    reconciler_key: str | None = None
    diff_builder_key: str | None = None
    verification_builder_key: str | None = None
    ui_description: str = ""
    example_prompts: tuple[str, ...] = ()
    natural_language_enabled: bool = False
    produces_dataset: bool = False
    produces_model_branches: bool = False
    model_reference_fields: tuple[str, ...] = ()
    accepted_model_families: tuple[str, ...] = ()
    accepted_model_covariances: tuple[str, ...] = ()
    required_polynomial_degree: int | None = None
    completed_fit_alternative: str | None = None
    percentile_inputs: str | None = None
    percentile_output: str | None = None
    proposal_notes: Mapping[str, str] = field(default_factory=dict)
    produced_dataset_kind: str | None = None
    accepted_dataset_kinds: tuple[str, ...] = ()
    consumes_input_frame: bool = True
    replayable_by_recipe: bool = False
    field_enums: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    field_schemas: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    spec_branches: tuple[Mapping[str, Any], ...] = ()
    capability_kind: str = "data_operation"
    top_level_exposure_note: str | None = None
    field_defaults: Mapping[str, Any] = field(default_factory=dict)
    kernel_only_input: bool = False
    model_evidence: tuple[str, ...] = ()
    completion_covariance_path: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.reference_resolver_key == "workflow.model_branch":
            if self.model_reference_fields or self.model_evidence not in ((), ("kernel",)):
                raise ValueError("Use only declared branch evidence with a branch selector.")
        elif bool(self.model_reference_fields) != bool(self.model_evidence) or set(self.model_evidence) - {"kernel", "completion"}:
            raise ValueError("Declare the saved evidence read by each model consumer.")
        if self.kernel_only_input and (self.consumes_input_frame or "kernel" not in self.model_evidence):
            raise ValueError("Only a saved model operation without frame inputs can use a kernel-only source.")
        field_names = set(self.fields)
        unknown_required = set(self.required) - field_names
        if unknown_required:
            raise ValueError(
                "workflow step required field(s) are undeclared: "
                + ", ".join(sorted(unknown_required))
            )
        unknown_types = set(self.field_types) - field_names
        if unknown_types:
            raise ValueError(
                "workflow step field type(s) are undeclared: "
                + ", ".join(sorted(unknown_types))
            )
        unknown_enums = set(self.field_enums) - field_names
        if unknown_enums:
            raise ValueError(
                "workflow step enum field(s) are undeclared: "
                + ", ".join(sorted(unknown_enums))
            )
        for name, values in self.field_enums.items():
            if not isinstance(values, tuple) or not values:
                raise ValueError(
                    f"workflow step field enum {name!r} must be a non-empty tuple"
                )
            if any(type(value) is not str or not value for value in values):
                raise ValueError(
                    f"workflow step field enum {name!r} must contain non-empty strings"
                )
            if len(set(values)) != len(values):
                raise ValueError(f"workflow step field enum {name!r} contains duplicates")
        unknown_schemas = set(self.field_schemas) - field_names
        if unknown_schemas:
            raise ValueError(
                "workflow step schema field(s) are undeclared: "
                + ", ".join(sorted(unknown_schemas))
            )
        for name, schema in self.field_schemas.items():
            if not isinstance(schema, Mapping) or not schema:
                raise ValueError(
                    f"workflow step field schema {name!r} must be a non-empty object"
                )
        if self.capability_kind not in CAPABILITY_KINDS:
            raise ValueError(
                "workflow step capability kind must be one of: "
                + ", ".join(sorted(CAPABILITY_KINDS))
            )
        if self.top_level_exposure_note is not None and not self.top_level_exposure_note.strip():
            raise ValueError("workflow step top-level exposure note must not be blank")
        if self.produces_dataset != (self.produced_dataset_kind is not None):
            raise ValueError(
                "workflow step dataset producer must declare exactly one produced_dataset_kind"
            )
        if self.produced_dataset_kind is not None and (
            type(self.produced_dataset_kind) is not str or not self.produced_dataset_kind.strip()
        ):
            raise ValueError("workflow step produced_dataset_kind must be a non-empty string")
        if any(type(item) is not str or not item for item in self.accepted_dataset_kinds):
            raise ValueError("workflow step accepted_dataset_kinds must contain non-empty strings")
        if len(set(self.accepted_dataset_kinds)) != len(self.accepted_dataset_kinds):
            raise ValueError("workflow step accepted_dataset_kinds contains duplicates")
        defaults = {
            name: {} for name in self.required
            if self.field_types.get(name) == "object" and accepts_empty_object(self.field_schemas.get(name))
        }
        unknown_defaults = set(self.field_defaults) - field_names
        if unknown_defaults:
            raise ValueError(
                "workflow step default field(s) are undeclared: " + ", ".join(sorted(unknown_defaults))
            )
        object.__setattr__(self, "field_defaults", {**dict(self.field_defaults), **defaults})
        object.__setattr__(self, "required", tuple(name for name in self.required if name not in defaults))

    def missing_fields(self, resolved):
        return [name for name in self.required if resolved.get(name) is None]

    def require_model_settings(self, family, covariance):
        from ..common.errors import OperationValidationError
        from ...refusals import refuse

        if not self.accepts_model_family(family):
            raise refuse(OperationValidationError,
                         f"{family} is incompatible. Supported models: {', '.join(self.accepted_model_families)}.",
                         field="model_family", choices=self.accepted_model_families)
        if self.accepted_model_covariances and covariance not in self.accepted_model_covariances:
            raise refuse(OperationValidationError,
                         f"{covariance} is incompatible. Required covariance: " + ", ".join(self.accepted_model_covariances),
                         field="covariance", choices=self.accepted_model_covariances)

    def accepts_model_family(self, family, *, require_declaration=False):
        if not self.accepted_model_families:
            return not require_declaration
        return family in self.accepted_model_families

    @property
    def gateway_required(self) -> str | None:
        if self.dispatcher_key == "capability_factory.custom_dispatcher":
            return "Use an admitted notebook option with a server-bound capability and containment gateway."
        if self.risk_level == "high" and self.confirmation_policy not in {
            "proposal_authorization", "proposal_confirmation",
        }:
            return "Use the dedicated confirmation gateway required by this operation."
        return None

    @property
    def allowed(self) -> frozenset[str]:
        return frozenset(self.fields)

    def to_payload(self) -> dict[str, Any]:
        return {
            "summary": self.summary,
            "required": list(self.required),
            "fields": dict(self.fields),
            "optional": sorted(set(self.fields) - set(self.required)),
            "field_types": dict(self.field_types),
            "field_enums": {
                name: list(values) for name, values in self.field_enums.items()
            },
            "field_schemas": {
                name: deepcopy(dict(schema))
                for name, schema in self.field_schemas.items()
            },
            **({"field_defaults": deepcopy(dict(self.field_defaults))} if self.field_defaults else {}),
            **({"spec_branches": deepcopy(list(self.spec_branches))} if self.spec_branches else {}),
            "semantic_validator_key": self.semantic_validator_key,
            "reference_resolver_key": self.reference_resolver_key,
            "column_extractor_key": self.column_extractor_key,
            "risk_class": self.risk_class,
            "confirmation_policy": self.confirmation_policy,
            "output_schema_ref": self.output_schema_ref,
            "dispatcher_key": self.dispatcher_key,
            "effect_level": self.effect_level,
            "scope_requirements": list(self.scope_requirements),
            "scope": self.scope,
            "risk_level": self.risk_level,
            "reconciler_key": self.reconciler_key,
            "diff_builder_key": self.diff_builder_key,
            "verification_builder_key": self.verification_builder_key,
            "ui_description": self.ui_description,
            "example_prompts": list(self.example_prompts),
            "natural_language_enabled": self.natural_language_enabled,
            "produces_dataset": self.produces_dataset,
            "produced_dataset_kind": self.produced_dataset_kind,
            "accepted_dataset_kinds": list(self.accepted_dataset_kinds),
            "consumes_input_frame": self.consumes_input_frame,
            "replayable_by_recipe": self.replayable_by_recipe,
            "capability_kind": self.capability_kind,
            "top_level_exposure_note": self.top_level_exposure_note,
        }

    def to_schema(self) -> dict[str, Any]:
        """Build the editable spec schema from the same field declarations."""

        type_map = {
            "string": "string",
            "list": "array",
            "object": "object",
            "nullable_string": ["string", "null"],
            "number": "number",
            "integer": "integer",
            "boolean": "boolean",
        }
        properties: dict[str, dict[str, Any]] = {}
        for name, description in self.fields.items():
            field_schema: dict[str, Any] = deepcopy(
                dict(self.field_schemas.get(name, {}))
            )
            field_schema.setdefault("description", description)
            declared_type = self.field_types.get(name)
            if declared_type is not None and "type" not in field_schema and "oneOf" not in field_schema:
                field_schema["type"] = type_map.get(declared_type, declared_type)
            if name in self.field_enums:
                field_schema["enum"] = list(self.field_enums[name])
            if name in self.field_defaults:
                field_schema["default"] = deepcopy(self.field_defaults[name])
            properties[name] = field_schema
        schema = closed_object(properties, required=self.required)
        if self.spec_branches:
            schema["oneOf"] = deepcopy(list(self.spec_branches))
        return schema


_EMPTY_OBJECT_REFUSING_KEYS = ("oneOf", "anyOf", "allOf", "not", "const", "enum")


def accepts_empty_object(schema: Any) -> bool:
    """Whether a declared object schema accepts {}: it names no required key and no minimum size."""

    if not isinstance(schema, Mapping):
        return False
    declared_type = schema.get("type")
    types = declared_type if isinstance(declared_type, list) else [declared_type]
    return ("object" in types and not schema.get("required") and not schema.get("minProperties")
            and not any(key in schema for key in _EMPTY_OBJECT_REFUSING_KEYS))


def with_field_defaults(contract, spec, *, fill_null_choices=False, report_choice=None):
    """Resolve declared defaults without changing supplied settings or sharing option dictionaries."""
    resolved = dict(spec)
    if contract is None:
        return resolved
    for name, value in contract.field_defaults.items():
        if resolved.get(name) is None:
            resolved[name] = deepcopy(value)
    for name in contract.required:
        if name in resolved and not (fill_null_choices and resolved[name] is None):
            continue
        choices = contract.field_enums.get(name, ())
        if len(choices) == 1:
            resolved[name] = choices[0]
            if report_choice:
                report_choice(name, choices[0])
    return resolved


def pack_step_contract(
    *,
    summary: str,
    fields: Mapping[str, str],
    required: tuple[str, ...],
    field_types: Mapping[str, str],
    dispatcher_key: str,
    output_schema_ref: str,
    field_enums: Mapping[str, tuple[str, ...]] | None = None,
    field_schemas: Mapping[str, Mapping[str, Any]] | None = None,
    consumes_input_frame: bool = True,
    accepted_dataset_kinds: tuple[str, ...] = ("derived_data", "prepared_data"),
    top_level_exposure_note: str | None = None,
    ui_description: str | None = None,
) -> StepSpecContract:
    """Build a non-top-level pack declaration for workflow composition."""

    return StepSpecContract(
        summary=summary,
        fields=dict(fields),
        required=tuple(required),
        field_types=dict(field_types),
        field_enums=dict(field_enums or {}),
        field_schemas=dict(field_schemas or {}),
        semantic_validator_key="p7.pack",
        column_extractor_key="p7.pack",
        output_schema_ref=output_schema_ref,
        dispatcher_key=dispatcher_key,
        ui_description=summary if ui_description is None else ui_description,
        capability_kind="pack",
        natural_language_enabled=False,
        produces_dataset=False,
        accepted_dataset_kinds=accepted_dataset_kinds,
        consumes_input_frame=consumes_input_frame,
        replayable_by_recipe=False,
        top_level_exposure_note=top_level_exposure_note,
    )
