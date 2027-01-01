"""Node -> OperationContract resolution + layer-1 structural validation.

Manifest-driven, ZERO per-estimator branches. Addressing is by stage/op_type only,
never by label. Semantic validation (column existence, estimability, role conflicts)
is NOT done here — it stays in the pipeline's per-estimator validators."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Mapping

from ..contracts.common import closed_object
from ..engine.capabilities import build_capabilities
from ..model_options import ModelOptionsError, canonicalize_model_options

EDITABLE_STAGE_MODEL = "model"


class OpOverrideError(ValueError):
    """A structural validation failure on op_overrides (unknown key / bad enum / type)."""


@dataclass(frozen=True)
class OperationContract:
    op_type: str
    schema_id: str
    editable_schema: list[dict[str, Any]]


class RerunCatalog:
    """One lazy capability snapshot for a graph read or a rerun submission."""

    @cached_property
    def models(self):
        caps = build_capabilities(for_rerun=True)
        if EDITABLE_STAGE_MODEL not in caps.get("editable_stages", ()):
            return {}
        return {entry["key"]: entry for entry in caps["model_types"] if entry["key"] != "auto"}

    def switch_requirements(self, writable):
        """Describe target controls from the same snapshot as the editable node."""
        from ..model_options import accepts_registered_options

        result = {}
        for key, entry in self.models.items():
            required = [p["key"] for p in entry.get("params", ()) if p.get("required")]
            result[key] = {
                "required_fields": required,
                "not_writable_fields": [field for field in required if field not in writable],
                "takes_model_options": accepts_registered_options(key),
            }
        return result


def _contract_for_model_type(op_type: str, catalog: RerunCatalog | None = None) -> OperationContract | None:
    models = (catalog or RerunCatalog()).models
    entry = models.get(op_type) if isinstance(op_type, str) else None
    if not entry or "params" not in entry or "schema_id" not in entry:
        return None
    schema = deepcopy(entry["params"])
    for param in schema:
        if param.get("key") == "model_type" and "options" not in param:
            param["options"] = [{"value": key, "label": model.get("label", key)} for key, model in models.items()]
    return OperationContract(op_type, entry["schema_id"], schema)


def resolve_operation_contract(
    *, stage: str | None, manifest: dict, catalog: RerunCatalog | None = None,
) -> OperationContract | None:
    """Prefer explicit declarations, then the longest registered prefix for an effective engine id."""
    if stage != EDITABLE_STAGE_MODEL:
        return None
    catalog = catalog or RerunCatalog()
    routing = manifest.get("model_routing") or {}
    effective = routing.get("effective_model_type") or ""
    for key in (routing.get("requested_model_type"), effective, manifest.get("requested_model_type")):
        if isinstance(key, str) and key in catalog.models:
            return _contract_for_model_type(key, catalog)
    if isinstance(effective, str) and effective:
        key = max((k for k in catalog.models if effective.startswith(f"{k}_")), key=len, default=None)
        if key:
            return _contract_for_model_type(key, catalog)
    return None


def resolve_overrides_target(
    contract: OperationContract, op_overrides: dict, *, catalog: RerunCatalog | None = None,
) -> OperationContract:
    """Validate a model switch against the target schema."""
    new_model = op_overrides.get("model_type")
    if not new_model or new_model == contract.op_type:
        return contract
    switched = _contract_for_model_type(new_model, catalog)
    if switched is None:
        raise OpOverrideError(f"Unknown model_type override: {new_model!r}")
    return switched


def _choice(value):
    return (isinstance(value, bool), value) if value is None or type(value) in (str, int, float, bool) else None


def control_problem(key, value, spec, *, wire=False):
    """Return one stable validation code and explanation for a declared edit."""
    kind = spec.get("kind")
    options = spec.get("options")
    if key == "model_options_binding":
        return "MODEL_OPTIONS_BINDING_CLIENT_MANAGED", "model_options_binding is server-managed"
    if spec.get("editable") is False:
        return "NON_EDITABLE_PARAM", f"Param {key!r} is not editable."
    if key == "model_options" or kind == "object" or kind == "json" and options:
        if not isinstance(value, dict):
            return "INVALID_PARAM_TYPE", f"Value for {key!r} must be an object"
        if key == "model_options":
            try:
                canonicalize_model_options(value)
            except ModelOptionsError as exc:
                return exc.code, str(exc)
        choices = value.keys()
    elif kind in {"columns", "multiselect"}:
        if isinstance(value, list):
            choices = value
        elif wire and isinstance(value, str):
            from ..run_request import parse_column_selector
            try:
                choices = parse_column_selector(value, key)
            except ValueError as exc:
                return "INVALID_PARAM_TYPE", str(exc)
        else:
            return "INVALID_PARAM_TYPE", f"Param {key!r} must be a list."
    else:
        if kind in {"radio", "select"} and _choice(value) is None:
            return "INVALID_PARAM_TYPE", f"Param {key!r} must be a scalar option value."
        if kind == "toggle" and not isinstance(value, bool):
            return "INVALID_PARAM_TYPE", f"Param {key!r} must be a boolean."
        if kind == "slider":
            if type(value) not in (int, float):
                return "INVALID_PARAM_TYPE", f"Param {key!r} must be a number."
            if type(spec.get("min")) in (int, float) and value < spec["min"]:
                return "PARAM_BELOW_MIN", f"Param {key!r} is below min."
            if type(spec.get("max")) in (int, float) and value > spec["max"]:
                return "PARAM_ABOVE_MAX", f"Param {key!r} is above max."
        choices = (value,)
    if options:
        allowed = {_choice(o["value"] if isinstance(o, dict) else o)
                   for o in options if not isinstance(o, dict) or "value" in o}
        allowed.discard(None)
        if any(_choice(item) not in allowed for item in choices):
            return "INVALID_PARAM_OPTION", f"Value not allowed for {key!r} in editable_schema options."
    return None


def validate_overrides(contract: OperationContract, op_overrides: dict) -> None:
    """Check only fields declared by the target or the generic model options transport."""
    by_key = {p["key"]: p for p in contract.editable_schema}
    for key, value in op_overrides.items():
        if key not in by_key and key not in {"model_options", "model_options_binding"}:
            raise OpOverrideError(f"Unknown field {key!r} for op {contract.op_type!r} ({contract.schema_id})")
        if problem := control_problem(key, value, by_key.get(key, {}), wire=True):
            code, message = problem
            raise OpOverrideError(code if code.startswith("MODEL_OPTIONS_") and key == "model_options" else message)


GENESIS_SELECTOR_SCHEMA_ID = "genesis.selector@v1"


def _genesis_column_kind(key: str, raw_kind: str | None) -> str:
    """Return the wire shape used by the Genesis model-parameter editor."""

    if raw_kind in {"columns", "multiselect"}:
        return "columns"
    return "column"


def _recipe_leaf_schema(
    field: Mapping[str, Any],
    columns: tuple[str, ...],
    *,
    server_owned: bool = False,
) -> dict[str, Any]:
    """Project one declared Recipe field without flattening its wire path."""

    property_schema: dict[str, Any] = {}
    kind = field.get("kind")
    declared_type = field.get("type")
    if kind in {"column", "column_name"}:
        property_schema["type"] = "string"
        property_schema["column_options"] = list(columns)
    elif kind == "positive_integer":
        property_schema["type"] = "integer"
        property_schema["minimum"] = 1
    elif kind == "integer":
        property_schema["type"] = "integer"
    elif kind == "boolean":
        property_schema["type"] = "boolean"
    elif declared_type in {"string", "integer", "number", "boolean", "array", "object"}:
        property_schema["type"] = declared_type

    allowed_values = field.get("allowed_values")
    enum_values = field.get("enum", allowed_values)
    if isinstance(enum_values, list) and enum_values:
        property_schema["enum"] = list(enum_values)
    for bound in ("minimum", "maximum"):
        value = field.get(bound)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            property_schema[bound] = value
    if field.get("nullable") is True:
        property_schema["nullable"] = True
    if server_owned or field.get("agent_editable") is False:
        property_schema["server_owned"] = True
    return property_schema


def _insert_recipe_field(
    schema: dict[str, Any],
    path: str,
    field: Mapping[str, Any],
    columns: tuple[str, ...],
    *,
    server_owned: bool = False,
) -> None:
    """Insert a dotted declaration into a nested object schema."""

    segments = [segment for segment in path.split(".") if segment]
    if not segments:
        return
    cursor = schema
    for segment in segments[:-1]:
        properties = cursor.setdefault("properties", {})
        existing = properties.get(segment)
        if existing is None:
            existing = closed_object({})
            properties[segment] = existing
        elif existing.get("type") != "object":
            raise ValueError(f"Recipe field path conflicts at {segment!r}")
        cursor = existing
    leaf_name = segments[-1]
    properties = cursor.setdefault("properties", {})
    properties[leaf_name] = _recipe_leaf_schema(
        field,
        columns,
        server_owned=server_owned,
    )
    if field.get("required") is True:
        required = cursor.setdefault("required", [])
        if leaf_name not in required:
            required.append(leaf_name)


def _recipe_option_schema(contract, columns: tuple[str, ...]) -> dict[str, Any]:
    raw_fields = (contract.parameter_vocabulary or {}).get("fields", {})
    if isinstance(raw_fields, list):
        fields = {
            str(item.get("path")): item
            for item in raw_fields
            if isinstance(item, Mapping) and item.get("path")
        }
    elif isinstance(raw_fields, Mapping):
        fields = {
            str(name): value
            for name, value in raw_fields.items()
            if isinstance(value, Mapping)
        }
    else:
        fields = {}
    schema: dict[str, Any] = closed_object({})
    for name, field in fields.items():
        _insert_recipe_field(schema, name, field, columns)
    for name in contract.source_option_fields:
        if name not in schema["properties"]:
            _insert_recipe_field(
                schema,
                name,
                {"kind": "column", "required": True},
                columns,
            )
        required = schema.setdefault("required", [])
        if name not in required:
            required.append(name)
    for name in contract.server_owned_option_fields:
        _insert_recipe_field(
            schema,
            name,
            {"type": "string", "required": True},
            columns,
            server_owned=True,
        )
    return schema


def _family_option_schema(family, columns: tuple[str, ...]) -> dict[str, Any]:
    from ..contracts.workflow.options import draft_family

    contract = draft_family(family)
    properties: dict[str, dict[str, Any]] = {}
    for name in contract.model_options_fields:
        property_schema: dict[str, Any] = {}
        if name in contract.model_options_column_fields:
            property_schema = {"type": "string", "column_options": list(columns)}
        elif name == "random_slope":
            property_schema = {"type": "boolean"}
        elif name in {"maxiter", "bootstrap_reps", "random_state"}:
            property_schema = {"type": "integer"}
        properties[name] = property_schema
    if contract.allows_covariance:
        properties.setdefault("covariance", {"type": "string", "enum": list(contract.genesis_covariances)})
    return closed_object(properties, required=contract.model_options_required_fields)


def _family_wire_projection(
    model_type: str,
    family: Any,
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Probe the declared family builder to discover its persisted wire keys."""

    if not family.builds_native_params:
        return {}, {}
    family_spec: dict[str, Any] = {
        "model_family": model_type,
        "branches": [{"branch_id": "schema_probe", "outcome": "__outcome__", "predictors": []}],
    }
    for field_name in family.context_spec_fields:
        if field_name in {"iv_endog", "iv_instruments"}:
            family_spec[field_name] = [f"__{field_name}__"]
        elif field_name == "did_mode":
            family_spec[field_name] = "cohort"
        else:
            family_spec[field_name] = f"__{field_name}__"
    try:
        projected = family.build_model_params(
            family_spec,
            {"outcome": "__outcome__"},
            [],
            "unadjusted",
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"MODEL_FAMILY_SCHEMA_PROJECTION_FAILED: {model_type}"
        ) from exc
    if not isinstance(projected, Mapping):
        raise ValueError(f"MODEL_FAMILY_SCHEMA_PROJECTION_FAILED: {model_type}")
    aliases: dict[str, list[str]] = {}
    for field_name in family.context_spec_fields:
        source_value = family_spec[field_name]
        matching = [
            str(key)
            for key, value in projected.items()
            if str(key) != field_name and value == source_value
        ]
        if matching:
            aliases[field_name] = sorted(matching)
    return dict(projected), aliases


def _family_context_wire_kind(
    field_name: str,
    family: Any,
    projected_params: Mapping[str, Any],
    projected_aliases: Mapping[str, list[str]],
) -> str:
    """Derive a context control's scalar/list shape from its family builder."""

    if field_name not in family.column_spec_fields:
        return "column"
    candidate_keys = [field_name, *projected_aliases.get(field_name, [])]
    if any(isinstance(projected_params.get(key), list) for key in candidate_keys):
        return "columns"
    return "column"


def _control(key, kind, label=None, *, required=False, options=None, **extra):
    item = {"key": key, "kind": kind, "label": label or key, "required": required}
    if options is not None:
        item["options"] = list(options)
    return {**item, **extra}


def _regression_controls(columns, predictors_required=True):
    return [
        _control("y", "column", "Dependent variable (y)", required=True, options=columns),
        _control("x", "columns", "Regressors (X)", required=predictors_required, options=columns),
    ]


def _auto_params(entries):
    from ..engine.registry import DEFAULT_BY_Y_TYPE

    params = [{"key": "model_type", "kind": "select", "label": "Model"}]
    seen = {"model_type", "model_options"}
    for key in sorted(set(DEFAULT_BY_Y_TYPE.values())):
        for item in (entries.get(key) or {}).get("params") or ():
            if isinstance(item, Mapping) and item.get("key") not in seen:
                seen.add(str(item.get("key")))
                params.append(item)
    return params


def _merge_control(controls, control):
    key = str(control.get("key") or "")
    if not key:
        return
    current = controls.get(key, {})
    merged = {**current, **control}
    if current.get("required") is True:
        merged["required"] = True
    controls[key] = merged


@dataclass(frozen=True)
class _EditorFields:
    columns: tuple[str, ...]
    family: Any
    projected: Mapping[str, Any]
    aliases: Mapping[str, list[str]]

    def column_kind(self, key):
        return _family_context_wire_kind(key, self.family, self.projected, self.aliases)

    def manifest_control(self, raw, models, recipe):
        control = dict(raw)
        key = str(control.get("key") or "")
        if key == "model_type":
            control.update(required=True, options=models)
        elif key == "model_options":
            control["kind"] = "object"
            control.pop("options", None)
            control["schema"] = (
                _recipe_option_schema(recipe, self.columns)
                if recipe is not None
                else _family_option_schema(self.family, self.columns)
            )
        elif key == "x" and self.family is not None:
            control["required"] = bool(self.family.requires_nonempty_predictors)
        elif self.family is not None and key in self.family.column_spec_fields:
            control.update(options=list(self.columns), kind=self.column_kind(key))
        elif key in {"x", "focal_x"} or control.get("kind") == "columns":
            kind = _genesis_column_kind(key, str(control.get("kind") or ""))
            control.update(options=list(self.columns), kind=kind)
        elif key.endswith(("_weight", "_col")):
            control.update(options=list(self.columns), kind="column")
        return control

    def context_control(self, key, kind, **fields):
        if key == "did_mode":
            from ..contracts.model.family import DID_MODE_VALUES
            return _control(key, "select", options=DID_MODE_VALUES, **fields)
        return _control(key, kind, options=self.columns, **fields)

    def add_context(self, controls):
        required = self.family.required_spec_fields
        for key in self.family.context_spec_fields:
            control = self.context_control(key, self.column_kind(key), required=key in required)
            if key in required and self.family.required_spec_field_mode == "any":
                control["satisfied_by"] = [field for field in required if field != key]
            _merge_control(controls, control)
        for source, aliases in self.aliases.items():
            if source in controls:
                controls[source]["satisfied_by"] = aliases
            for alias in aliases:
                if alias in controls:
                    controls[alias]["server_projection_of"] = source
                else:
                    kind = "columns" if isinstance(self.projected.get(alias), list) else "column"
                    _merge_control(controls, self.context_control(alias, kind, server_projection_of=source))
        if "did_mode" in self.projected and "did_mode" not in controls:
            _merge_control(controls, self.context_control("did_mode", "select", server_projection=True))


def _entries(manifest, name):
    return {str(item["key"]): item for item in manifest.get(name, [])
            if isinstance(item, Mapping) and item.get("key")}


def _execution_controls(manifest, columns):
    from ..contracts.model.family import WORKFLOW_SPLIT_KINDS
    from ..engine.cs_attgt import CS_BASE_PERIOD_VALUES, CS_CONTROL_GROUP_VALUES, CS_EST_METHOD_VALUES

    for key, kind, label in (
        ("focal_x", "columns", "Focal explanatory variable(s)"),
        ("prediction_entity_column", "column", "Prediction entity column"),
        ("prediction_group_column", "column", "Prediction group column"),
        ("prediction_time_column", "column", "Prediction time column"),
    ):
        yield _control(key, kind, label, options=columns)
    yield _control("imputation", "json", "Imputation request")
    yield _control("by_group", "json", "By-group request")
    for key, options in (
        ("prediction_model_type", sorted(_entries(manifest, "prediction_models"))),
        ("prediction_sampling_method", sorted(_entries(manifest, "sampling_methods"))),
        ("prediction_data_structure", WORKFLOW_SPLIT_KINDS),
        ("cs_control_group", CS_CONTROL_GROUP_VALUES),
        ("cs_est_method", CS_EST_METHOD_VALUES),
        ("cs_base_period", CS_BASE_PERIOD_VALUES),
    ):
        yield _control(key, "select", options=options)
    for key, kind in (
        ("prediction_cv_folds", "integer"),
        ("prediction_final_holdout_fraction", "number"),
        ("cs_anticipation", "integer"),
        ("prediction_shuffle", "toggle"),
        ("honest_did", "toggle"),
    ):
        yield _control(key, kind)


def genesis_model_editor_schema(
    model_type: str | None,
    columns: tuple[str, ...],
) -> tuple[str, list[dict[str, Any]]]:
    """Bind the live manifest and the owning family or recipe to one table."""
    from ..contracts.model.family import model_family_contract
    from ..contracts.workflow.recipes import recipe_contract_for_model_type
    from ..engine.capabilities import build_capabilities

    manifest = build_capabilities()
    entries = _entries(manifest, "model_types")
    models = sorted(entries)
    selected = model_type or "auto"
    if selected not in entries:
        raise ValueError(f"MODEL_TYPE_UNSUPPORTED: {selected}")
    if model_type is None:
        return GENESIS_SELECTOR_SCHEMA_ID, [
            _control("model_type", "select", "Model", required=True, options=models),
            *_regression_controls(columns),
        ]
    entry = entries[selected]
    recipe = recipe_contract_for_model_type(selected)
    is_selector = entry.get("group") == "auto"
    family = None if recipe is not None or is_selector else model_family_contract(selected)
    projection = _family_wire_projection(selected, family) if family is not None else ({}, {})
    fields = _EditorFields(columns, family, *projection)
    controls: dict[str, dict[str, Any]] = {}
    for raw in _auto_params(entries) if is_selector else entry.get("params") or ():
        if isinstance(raw, Mapping):
            _merge_control(controls, fields.manifest_control(raw, models, recipe))
    if recipe is None:
        for control in _regression_controls(columns, bool(family is None or family.requires_nonempty_predictors)):
            _merge_control(controls, control)
    if family is not None:
        fields.add_context(controls)
        if family.cluster_field:
            _merge_control(controls, _control(family.cluster_field, "column", "Cluster variable (default: entity)", options=columns))
    for control in _execution_controls(manifest, columns):
        _merge_control(controls, control)
    return str(entry.get("schema_id") or f"{selected}@v1"), list(controls.values())


def bind_genesis_recipe_server_owned_options(
    model_type: str,
    value: object,
    *,
    upload_sha256: str,
) -> object:
    """Bind Recipe-owned source identity while rejecting a forged replacement."""

    from ..contracts.workflow.recipes import recipe_contract_for_model_type

    contract = recipe_contract_for_model_type(model_type)
    if contract is None or not contract.server_owned_option_fields:
        return value
    if not isinstance(value, Mapping):
        return value
    if not isinstance(upload_sha256, str) or not upload_sha256:
        raise ValueError("RECIPE_SOURCE_BINDING_INVALID")
    source_reference = f"upload:{upload_sha256}"
    bound = dict(value)
    for field_name in contract.server_owned_option_fields:
        if field_name in bound and bound[field_name] != source_reference:
            raise ValueError(
                "RECIPE_SERVER_OWNED_OPTION_MISMATCH: "
                f"{model_type}.{field_name} must match the pinned upload"
            )
        bound[field_name] = source_reference
    return bound
