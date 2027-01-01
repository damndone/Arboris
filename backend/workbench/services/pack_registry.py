"""Declaration-driven registry for the statistical capabilities frozen in P7.

The registry owns capability identity and adapter coverage.  It deliberately
does not know about the workflow executor's dispatch branches; a workflow
step receives one registry entry and the generic runtime invokes that entry.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Literal, TypeAlias

import pandas as pd

from ..contracts.model.result_versions import FIT_POLICY_KEY, recorded_fit_policy
from ..contracts.pack_options import OPTION_VOCABULARIES
from ..research_contracts import P7PackAdapterError, structure_key, validated_input
from workbench.contracts.common.field_semantics import LEVEL_KINDS, level_schema
from ..contracts.pack_requests import REQUIRED_BINDING_GUIDANCE, declare_request_schemas

from ..contracts.pack_families import InputMode, P7FamilyDeclaration, P7PackRegistryError, P7_FAMILY_DECLARATIONS


OperationId: TypeAlias = str
P7BindingShape: TypeAlias = Literal["column", "columns", "column_or_columns"]
Request = Mapping[str, object]
Result = Mapping[str, object]
RequestValidator: TypeAlias = Callable[[Request], Request]
ColumnExtractor: TypeAlias = Callable[[Request], tuple[str, ...]]
Executor: TypeAlias = Callable[[pd.DataFrame | None, Request], Result]
ResultValidator: TypeAlias = Callable[[Result], None]
FrameRequestValidator: TypeAlias = Callable[[pd.DataFrame | None, Request], None]


def pack_result_status(result: Mapping[str, Any]) -> tuple[object, Mapping[str, Any]]:
    """Check both envelope shapes without accepting a conflicting completion."""
    nested = result.get("result")
    status = result.get("status")
    if isinstance(nested, Mapping) and "status" in nested:
        inner = nested["status"]
        if status is not None and inner != status:
            raise P7PackRegistryError("Rebuild the result with consistent outer and inner status")
        if status is None:
            return inner, nested
    return status, result


class P7RequestError(P7PackAdapterError, P7PackRegistryError):
    """Invalid request fields are catchable at either public validation boundary."""


def _detached(value):
    if isinstance(value, Mapping):
        return {key: _detached(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_detached(item) for item in value]
    return deepcopy(value)


def _no_frame_preflight(
    _frame: pd.DataFrame | None,
    _request: Request,
) -> None:
    """Default for declarations whose safety contract is frame-independent."""


@dataclass(frozen=True)
class P7RequestSchema:
    """The typed request surface shared by validation and Agent publication.

    P7 adapters receive one common envelope, but each operation owns different
    binding keys and option requirements. Keeping that shape beside the
    registry projection prevents the workflow vocabulary from collapsing every
    pack into ``object`` and forcing an Agent to guess the inner fields.
    """

    required_bindings: tuple[str, ...]
    binding_shapes: Mapping[str, P7BindingShape]
    required_options: tuple[str, ...] = ()
    option_shapes: Mapping[str, str] = field(default_factory=dict)
    option_enums: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    option_levels: Mapping[str, str] = field(default_factory=dict)
    nullable_options: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        option_shapes = dict(self.option_shapes or {})
        option_enums = {key: tuple(values) for key, values in (self.option_enums or {}).items()}
        option_levels = dict(self.option_levels or {})
        object.__setattr__(self, "binding_shapes", MappingProxyType(dict(self.binding_shapes)))
        object.__setattr__(self, "option_shapes", MappingProxyType(option_shapes))
        object.__setattr__(self, "option_enums", MappingProxyType(option_enums))
        object.__setattr__(self, "option_levels", MappingProxyType(option_levels))
        nullable = frozenset(self.nullable_options)
        if nullable - (option_shapes.keys() - set(self.required_options) - option_enums.keys()):
            raise P7PackRegistryError("Only declared optional fields without a closed vocabulary can be nullable")
        object.__setattr__(self, "nullable_options", nullable)
        misdeclared = sorted(name for name, kind in option_levels.items()
                             if option_shapes.get(name) != "number" or kind not in LEVEL_KINDS)
        if misdeclared:
            raise P7PackRegistryError(
                "P7 request level option(s) need a number shape and a declared level kind: "
                + ", ".join(misdeclared)
            )
        binding_names = set(self.binding_shapes)
        if not set(self.required_bindings) <= binding_names:
            raise P7PackRegistryError(
                "P7 request required binding(s) are undeclared: "
                + ", ".join(sorted(set(self.required_bindings) - binding_names))
            )
        if len(set(self.required_bindings)) != len(self.required_bindings):
            raise P7PackRegistryError("P7 request required bindings contain duplicates")
        if not set(self.required_options) <= set(option_shapes) | set(option_enums):
            missing = set(self.required_options) - (set(option_shapes) | set(option_enums))
            raise P7PackRegistryError(
                "P7 request required option(s) have no declared shape: "
                + ", ".join(sorted(missing))
            )
        if not set(option_enums) <= set(option_shapes):
            raise P7PackRegistryError(
                "P7 request option enum(s) have no declared shape: "
                + ", ".join(sorted(set(option_enums) - set(option_shapes)))
            )

    @property
    def optional_bindings(self) -> tuple[str, ...]:
        return tuple(name for name in self.binding_shapes if name not in self.required_bindings)

    @staticmethod
    def _value_matches_shape(value: object, shape: str) -> bool:
        if shape == "string":
            return type(value) is str
        if shape == "boolean":
            return type(value) is bool
        if shape == "integer":
            return type(value) is int
        if shape == "number":
            return type(value) in {int, float} and not isinstance(value, bool)
        if shape == "array":
            return isinstance(value, list)
        if shape == "object":
            return isinstance(value, Mapping)
        if shape == "nullable_string":
            return value is None or type(value) is str
        if shape == "label":
            return (type(value) is str and bool(value)) or type(value) in {int, float}
        if shape == "any":
            return True
        raise P7PackRegistryError(f"unknown P7 request value shape: {shape}")

    def validate(self, request: Request) -> Request:
        """Validate the declaration-owned envelope fields before adapter code."""

        bindings = request.get("column_bindings")
        if not isinstance(bindings, Mapping):
            raise P7RequestError("P7 pack request column_bindings must be an object")
        unknown = bindings.keys() - self.binding_shapes.keys()
        missing = set(self.required_bindings) - bindings.keys()
        if unknown:
            raise P7RequestError("P7 pack column_bindings contains unknown field(s): " + ", ".join(sorted(unknown)))
        if missing:
            raise P7RequestError("P7 pack column_bindings is missing: " + ", ".join(sorted(missing)))
        for name, value in bindings.items():
            shape = self.binding_shapes[name]
            if type(value) is str and shape in ("column", "column_or_columns"):
                if not value:
                    raise P7RequestError(f"P7 pack binding {name} must not be empty")
                continue
            if shape == "column":
                raise P7RequestError(f"P7 pack binding {name} must be one column name")
            if not isinstance(value, list) or not value or any(type(item) is not str or not item for item in value):
                expected = "column name or column-name list" if shape == "column_or_columns" else "non-empty column-name list"
                raise P7RequestError(f"P7 pack binding {name} must be a {expected}")
            if len(set(value)) != len(value):
                raise P7RequestError(f"P7 pack binding {name} contains duplicates")
        options = request.get("options")
        if not isinstance(options, Mapping):
            raise P7RequestError("P7 pack request options must be an object")
        unknown_options = set(options) - set(self.option_shapes)
        if unknown_options:
            raise P7RequestError(
                "P7 pack options contains unknown field(s): "
                + ", ".join(sorted(unknown_options))
            )
        missing_options = set(self.required_options) - set(options)
        if missing_options:
            raise P7RequestError(
                "P7 pack options are missing: " + ", ".join(sorted(missing_options))
            )
        for name, shape in self.option_shapes.items():
            if name not in options:
                continue
            if options[name] is None and name not in self.required_options:
                if name in self.nullable_options or shape == "nullable_string":
                    continue
                raise P7RequestError(f"P7 pack option {name} cannot be null. Specify a valid value or omit it.")
            if not self._value_matches_shape(options[name], shape):
                raise P7RequestError(
                    f"P7 pack option {name} must have shape {shape}"
                )
        if FIT_POLICY_KEY in options:
            try:
                recorded_fit_policy(options)
            except ValueError as exc:
                raise P7RequestError(f"Invalid {FIT_POLICY_KEY}. {exc}") from exc
        for name, values in self.option_enums.items():
            if name in options and options[name] not in values:
                raise P7RequestError(
                    f"P7 pack option {name} must be one of: " + ", ".join(values)
                )
        return request

    @staticmethod
    def _binding_schema(shape: P7BindingShape) -> dict[str, Any]:
        if shape == "column":
            return {"type": "string", "minLength": 1}
        if shape == "columns":
            return {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "minItems": 1,
            }
        return {
            "oneOf": [
                {"type": "string", "minLength": 1},
                {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "minItems": 1,
                },
            ]
        }

    @staticmethod
    def _option_schema(shape: str) -> dict[str, Any]:
        if shape == "nullable_string":
            return {"type": ["string", "null"]}
        if shape == "label":
            return {"type": ["string", "number"]}
        if shape == "any":
            return {}
        return {"type": shape}

    def field_schemas(self) -> dict[str, dict[str, Any]]:
        """Return nested schemas for the workflow step's two P7 fields."""

        return {
            "column_bindings": {
                "type": "object",
                "required": list(self.required_bindings),
                "properties": {
                    name: {**self._binding_schema(shape),
                           **({"description": REQUIRED_BINDING_GUIDANCE[name]}
                              if name in self.required_bindings and name in REQUIRED_BINDING_GUIDANCE else {})}
                    for name, shape in self.binding_shapes.items()
                },
                "additionalProperties": False,
            },
            "options": {
                "type": "object",
                "required": list(self.required_options),
                "properties": {
                    name: {
                        **self._option_schema(shape),
                        **(
                            {"nullable": True}
                            if name in self.nullable_options
                            else {}
                        ),
                        **(
                            {"enum": list(self.option_enums[name])}
                            if name in self.option_enums
                            else {}
                        ),
                        **(
                            level_schema(self.option_levels[name])
                            if name in self.option_levels
                            else {}
                        ),
                    }
                    for name, shape in self.option_shapes.items()
                },
                "additionalProperties": False,
            },
        }


@dataclass(frozen=True)
class P7PackOperation:
    """One typed adapter declaration projected from a P7 contract family."""

    operation_id: OperationId
    pack_family: str
    input_mode: InputMode
    validate_request: RequestValidator
    extract_columns: ColumnExtractor
    execute: Executor
    validate_result: ResultValidator
    validate_frame_request: FrameRequestValidator = _no_frame_preflight
    request_schema: P7RequestSchema = field(
        default_factory=lambda: P7RequestSchema((), {})
    )
    has_frame_preflight: bool = False
    validate_bounded_input: FrameRequestValidator | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.operation_id, str) or not self.operation_id:
            raise P7PackRegistryError("P7 operation_id must be a non-empty string")
        if not isinstance(self.pack_family, str) or not self.pack_family:
            raise P7PackRegistryError("P7 pack family must be a non-empty string")
        if self.input_mode not in {"frame", "typed"}:
            raise P7PackRegistryError(
                f"P7 operation {self.operation_id!r} has an unsupported input mode"
            )
        for field_name in (
            "validate_request",
            "extract_columns",
            "execute",
            "validate_result",
            "validate_frame_request",
        ):
            if not callable(getattr(self, field_name)):
                raise P7PackRegistryError(
                    f"P7 operation {self.operation_id!r} has no callable {field_name}"
                )
        if self.validate_bounded_input is not None and not callable(self.validate_bounded_input):
            raise P7PackRegistryError(f"P7 operation {self.operation_id!r} has no callable validate_bounded_input")
        if not isinstance(self.request_schema, P7RequestSchema):
            raise P7PackRegistryError(
                f"P7 operation {self.operation_id!r} has no request schema"
            )

    def validate(self, request: Request) -> Request:
        """Validate the adapter request and its registry-declared input mode."""

        if request.get("operation_id") != self.operation_id:
            raise P7PackRegistryError(
                f"P7 registry entry {self.operation_id!r} cannot validate "
                f"request operation_id={request.get('operation_id')!r}"
            )
        if request.get("input_mode") != self.input_mode:
            raise P7PackRegistryError(
                f"P7 operation {self.operation_id!r} requires input_mode={self.input_mode!r}"
            )
        from .pack_adapters.handlers import DeclaredRequest

        if type(self.validate_request) is DeclaredRequest:
            return self.validate_request.validate(request, self.request_schema)
        before = structure_key(request, None)
        validated = self.validate_request(request)
        if before is None or before != structure_key(validated, None):
            raise P7PackRegistryError("The adapter changed a declared parameter. Submit the new request for review.")
        self.request_schema.validate(validated)
        return validated

    def preflight(self, frame: pd.DataFrame | None, request: Request, *, revision=None) -> Request:
        """Validate the resolved source each time, including on a compiled request."""
        validated = validated_input(self, request, revision)
        self._check_frame(frame, validated)
        return validated

    def _check_frame(self, frame, validated, *, bounded=False):
        before = structure_key(validated, None)
        if before is None:
            validated = _detached(validated)
            before = structure_key(validated, None)
        checks = (self.validate_frame_request, self.validate_bounded_input) if bounded else (self.validate_frame_request,)
        for check in checks:
            if check is not None:
                check(frame, validated)
                if before is not None and before != structure_key(validated, None):
                    raise P7PackRegistryError("The frame check changed a declared parameter. Submit the new request for review.")

    @property
    def has_input_preflight(self) -> bool:
        return self.has_frame_preflight or self.validate_bounded_input is not None

    def preflight_inputs(self, frame: pd.DataFrame | None, request: Request, *, revision=None) -> Request:
        """Run declared checks on a direct input already bounded by the plan preflight budget."""
        validated = validated_input(self, request, revision)
        self.check_bounded_input(frame, validated)
        return validated

    def check_bounded_input(self, frame: pd.DataFrame | None, validated: Request) -> None:
        if not self.has_input_preflight:
            raise P7PackRegistryError(f"No input check is declared for {self.operation_id}")
        self._check_frame(frame, validated, bounded=True)


def declared_p7_operation_ids(
    declarations: Sequence[P7FamilyDeclaration] = P7_FAMILY_DECLARATIONS,
) -> frozenset[str]:
    """Derive the complete P7 denominator from live family declarations."""

    operation_ids: set[str] = set()
    for declaration in declarations:
        duplicate = operation_ids.intersection(declaration.operation_ids)
        if duplicate:
            raise P7PackRegistryError(
                "duplicate P7 operation declaration(s): "
                + ", ".join(sorted(duplicate))
            )
        operation_ids.update(declaration.operation_ids)
    return frozenset(operation_ids)


def _request_schema(
    required_bindings: tuple[str, ...] = (),
    *,
    optional_bindings: tuple[str, ...] = (),
    nullable_options: tuple[str, ...] = (),
    binding_shapes: Mapping[str, P7BindingShape] | None = None,
    required_options: tuple[str, ...] = (),
    option_shapes: Mapping[str, str] | None = None,
    option_enums: Mapping[str, tuple[str, ...]] | None = None,
    option_levels: Mapping[str, str] | None = None,
) -> P7RequestSchema:
    shapes = dict(binding_shapes or {})
    for name in (*required_bindings, *optional_bindings):
        shapes.setdefault(name, "column")
    options = dict(option_shapes or {})
    for name in required_options:
        options.setdefault(name, "any")
    return P7RequestSchema(
        required_bindings=required_bindings,
        binding_shapes=shapes,
        required_options=required_options,
        option_shapes=options,
        option_enums=dict(option_enums or {}),
        option_levels=dict(option_levels or {}),
        nullable_options=frozenset(nullable_options),
    )


P7_REQUEST_SCHEMAS: dict[str, P7RequestSchema] = {}


def _register_request_schema(
    operation_ids: Iterable[str],
    schema: P7RequestSchema,
) -> None:
    for operation_id in operation_ids:
        if operation_id in P7_REQUEST_SCHEMAS:
            raise P7PackRegistryError(
                f"duplicate P7 request schema declaration: {operation_id}"
            )
        vocabulary = OPTION_VOCABULARIES.get(operation_id, {})
        undeclared = set(vocabulary) - set(schema.option_shapes)
        if undeclared:
            raise P7PackRegistryError(
                f"{operation_id}: vocabulary for undeclared option(s): " + ", ".join(sorted(undeclared))
            )
        P7_REQUEST_SCHEMAS[operation_id] = replace(schema, option_enums={**schema.option_enums, **vocabulary})


declare_request_schemas(_register_request_schema, _request_schema)

if set(P7_REQUEST_SCHEMAS) != set(declared_p7_operation_ids()):
    missing = set(declared_p7_operation_ids()) - set(P7_REQUEST_SCHEMAS)
    extra = set(P7_REQUEST_SCHEMAS) - set(declared_p7_operation_ids())
    detail = []
    if missing:
        detail.append("missing request schemas: " + ", ".join(sorted(missing)))
    if extra:
        detail.append("undeclared request schemas: " + ", ".join(sorted(extra)))
    raise P7PackRegistryError("; ".join(detail))


def p7_request_schema(operation_id: str) -> P7RequestSchema:
    try:
        return P7_REQUEST_SCHEMAS[operation_id]
    except KeyError as exc:
        raise P7PackRegistryError(
            f"P7 operation has no request schema: {operation_id!r}"
        ) from exc


class P7PackRegistry:
    """Immutable lookup table with exact declaration-to-adapter coverage."""

    def __init__(self, operations: Iterable[P7PackOperation]) -> None:
        by_id: dict[str, P7PackOperation] = {}
        for operation in operations:
            if operation.operation_id in by_id:
                raise P7PackRegistryError(
                    f"duplicate P7 adapter declaration: {operation.operation_id}"
                )
            by_id[operation.operation_id] = operation
        if not by_id:
            raise P7PackRegistryError("P7 adapter registry must not be empty")
        self._by_id = by_id

    def operation_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._by_id))

    def get(self, operation_id: str) -> P7PackOperation:
        try:
            return self._by_id[operation_id]
        except KeyError as exc:
            raise P7PackRegistryError(
                f"P7 operation is not registered: {operation_id!r}"
            ) from exc

    def assert_covers(self, declarations: Sequence[P7FamilyDeclaration]) -> None:
        declared = declared_p7_operation_ids(declarations)
        registered = frozenset(self._by_id)
        missing = declared - registered
        extra = registered - declared
        if missing or extra:
            details: list[str] = []
            if missing:
                details.append("missing adapters: " + ", ".join(sorted(missing)))
            if extra:
                details.append("undeclared adapters: " + ", ".join(sorted(extra)))
            raise P7PackRegistryError("; ".join(details))


def _build_initial_operations() -> tuple[P7PackOperation, ...]:
    from .pack_adapters import p7_family_adapter

    operations: list[P7PackOperation] = []
    for declaration in P7_FAMILY_DECLARATIONS:
        adapter = p7_family_adapter(declaration.pack_family)
        operations.extend(
            P7PackOperation(
                operation_id=operation_id,
                pack_family=declaration.pack_family,
                input_mode=declaration.input_mode,
                validate_request=handler.validate_request,
                extract_columns=adapter.extract_columns,
                execute=handler.execute,
                validate_result=handler.validate_result,
                validate_frame_request=handler.validate_frame_request,
                validate_bounded_input=adapter.bounded_input_validator(operation_id),
                request_schema=p7_request_schema(operation_id),
                has_frame_preflight=declaration.consumes_input_frame and handler.has_frame_preflight,
            )
            for operation_id, handler in adapter.handlers.items()
        )
    return tuple(operations)


p7_pack_registry = P7PackRegistry(_build_initial_operations())
p7_pack_registry.assert_covers(P7_FAMILY_DECLARATIONS)


_SOURCE_BINDINGS = {name: family for family in P7_FAMILY_DECLARATIONS if family.source_binding
                    for name in family.operation_ids}


def source_option_schema(operation, schema):
    """Publish the exact alternatives accepted before compilation, keeping the executor contract intact."""
    family = _SOURCE_BINDINGS.get(operation)
    if not family:
        return schema
    required = schema["required"]
    columns = family.option_column_fields
    return {**schema, "required": [k for k in required if k not in family.source_fields],
            "anyOf": [{"required": required}, {"required": list(columns)}],
            "description": f"For direct inputs bind {', '.join(columns)} in options. "
                           f"Workbench derives missing {', '.join(family.source_fields)} before review. "
                           "Keep explicit restrictions. List each period separately."}


def bind_source_options(steps, frame):
    """Resolve only declared, missing fields on the verified primary table before approval."""
    from ..contracts.common.errors import OperationValidationError
    from ..research_contracts import binding_note, check_frame_size

    result = list(steps)
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or not isinstance(step.get("operation_id"), str):
            continue
        op = step["operation_id"]
        family = _SOURCE_BINDINGS.get(op)
        if not family or not isinstance(step.get("spec"), dict):
            continue
        from ..contracts.workflow.vocabulary import canonical_step_spec

        spec = canonical_step_spec(op, step["spec"], step.get("step_id"))
        bindings = spec.get("column_bindings")
        if isinstance(bindings, dict) and isinstance(spec.get("options", {}), dict):
            misplaced = set(bindings).intersection(family.option_column_fields)
            if misplaced:
                if misplaced.intersection(spec.get("options", {})):
                    raise OperationValidationError(f"{op}: bind each role once, under options.")
                spec = {**spec, "column_bindings": {k: v for k, v in bindings.items() if k not in misplaced},
                        "options": {**spec.get("options", {}), **{k: bindings[k] for k in sorted(misplaced)}}}
                binding_note(f"{op}: moved declared column roles to options: {', '.join(sorted(misplaced))}.")
        result[index] = {**step, "spec": spec}
        options, bindings = spec.get("options"), spec.get("column_bindings")
        if not isinstance(options, dict) or not isinstance(bindings, dict):
            continue
        missing = [k for k in family.source_fields if k not in options]
        if not missing or not all(k in options for k in family.option_column_fields):
            continue
        if "source" in step or "source" in spec or step.get("depends_on"):
            raise OperationValidationError(f"{op} needs explicit settings for a dependent input. "
                                           "Review its produced table before binding the columns.")
        source = frame() if callable(frame) else frame
        if source is None:
            raise OperationValidationError(f"{op} needs the verified input table for the selected columns.")
        try:
            check_frame_size(source, op)
            values = family.source_binding(source, bindings, options)
            resolved = {**values, **options}
        except (ValueError, TypeError, KeyError) as exc:
            raise OperationValidationError(f"{op} input binding failed: {exc}") from exc
        binding_note(f"{op}: bound {', '.join(missing)} from the selected source columns before review.")
        result[index] = {**step, "spec": {**spec, "options": resolved}}
    return result


def bind_proposal_source(arguments, root):
    from ..contracts.common.errors import OperationValidationError
    from ..statistical_exploration import resolve_statistical_source

    changes = arguments["changes"]
    steps = changes.get("steps")
    if not isinstance(steps, list) or not any(isinstance(s, dict) and isinstance(s.get("operation_id"), str)
                                              and s["operation_id"] in _SOURCE_BINDINGS for s in steps):
        return arguments, None
    target, pins = arguments["target"], dict(arguments["preconditions"])
    source = frame = None

    def verified_source():
        nonlocal frame, source
        if frame is None:
            try:
                source, frame = resolve_statistical_source(
                    root, source_run_id=target["run_id"], source_node_id=target["node_ref"],
                    source_artifact_id=target["artifact_id"])
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise OperationValidationError("Inspect the current registered input before binding roles.") from exc
            digest = source["source_sha256"]
            if pins.setdefault("source_artifact_fingerprint", digest) != digest:
                raise OperationValidationError("The input version changed. Inspect the selected source again.")
        return frame

    bound = bind_source_options(steps, verified_source)
    snapshot = (source, frame) if source is not None else None
    return {**arguments, "preconditions": pins, "changes": {**changes, "steps": bound}}, snapshot


def p7_workflow_step_contracts() -> dict[str, object]:
    """Project every registered adapter into the P3 workflow-step seam."""

    from ..contracts.workflow.contracts import pack_step_contract

    contracts: dict[str, object] = {}
    for declaration in P7_FAMILY_DECLARATIONS:
        for operation_id in sorted(declaration.operation_ids):
            operation = p7_pack_registry.get(operation_id)
            contracts[operation_id] = pack_step_contract(
                summary=f"{declaration.pack_family.replace('_', ' ').capitalize()}.",
                ui_description=(
                    f"{declaration.pack_family.replace('_', ' ').capitalize()} method (typed adapter)."
                ),
                fields={
                    "input_mode": (
                        "Registry-declared adapter input mode; it is not inferred from the data."
                    ),
                    "column_bindings": (
                        "Which columns of the dataset play which role."
                    ),
                    "options": (
                        "Settings for this method; each is checked against the method's contract."
                    ),
                },
                required=("input_mode", "column_bindings", "options"),
                field_types={
                    "input_mode": "string",
                    "column_bindings": "object",
                    "options": "object",
                },
                field_enums={"input_mode": (operation.input_mode,)},
                field_schemas=operation.request_schema.field_schemas(),
                dispatcher_key="workbench.agent.workflow_runtime.p7_pack",
                output_schema_ref=declaration.result_contract,
                consumes_input_frame=declaration.consumes_input_frame,
                accepted_dataset_kinds=("derived_data", "prepared_data"),
                top_level_exposure_note=(
                    f"Composable {declaration.pack_family} step; it is not a standalone "
                    "natural-language proposal until a separate top-level declaration exists."
                ),
            )
            if operation.pack_family != declaration.pack_family:
                raise P7PackRegistryError(
                    f"P7 operation {operation_id!r} is assigned to the wrong family"
                )
    return contracts


__all__ = [
    "P7FamilyDeclaration",
    "P7RequestSchema",
    "P7PackOperation",
    "P7PackRegistry",
    "P7PackRegistryError",
    "P7_FAMILY_DECLARATIONS",
    "declared_p7_operation_ids",
    "p7_request_schema",
    "P7_REQUEST_SCHEMAS",
    "p7_workflow_step_contracts",
    "p7_pack_registry",
]
