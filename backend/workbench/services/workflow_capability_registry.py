"""Live declaration registry for workflow-executable capability gaps."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


WORKFLOW_CAPABILITY_DISPATCHER = "workbench.agent.workflow_runtime.workflow_capability"


class WorkflowCapabilityRegistryError(ValueError):
    """A capability declaration cannot be safely published or resolved."""


@dataclass(frozen=True)
class WorkflowCapabilityOperation:
    operation_id: str
    kind: str
    summary: str
    adapter_key: str
    input_mode: str = "frame"
    request_schema: Mapping[str, Any] = None  # type: ignore[assignment]
    output_schema_ref: str = ""
    produces_dataset: bool = False
    dataset_kind: str | None = None
    accepted_dataset_kinds: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.operation_id, str) or not self.operation_id:
            raise WorkflowCapabilityRegistryError("workflow capability operation_id is required")
        if not isinstance(self.adapter_key, str) or not self.adapter_key:
            raise WorkflowCapabilityRegistryError("workflow capability adapter is required")
        if self.input_mode != "frame":
            raise WorkflowCapabilityRegistryError("workflow capability input_mode must be frame")
        from .workflow_capability_adapters import get_workflow_capability_adapter

        try:
            get_workflow_capability_adapter(self.adapter_key)
        except KeyError as exc:
            raise WorkflowCapabilityRegistryError(str(exc)) from exc
        if not isinstance(self.request_schema, Mapping):
            raise WorkflowCapabilityRegistryError("workflow capability request_schema is required")
        if not self.output_schema_ref:
            raise WorkflowCapabilityRegistryError("workflow capability output_schema_ref is required")
        if self.produces_dataset != (self.dataset_kind is not None):
            raise WorkflowCapabilityRegistryError(
                "workflow capability dataset producer must declare exactly one dataset_kind"
            )
    def _adapter(self):
        from .workflow_capability_adapters import get_workflow_capability_adapter

        return get_workflow_capability_adapter(self.adapter_key)

    def validate_request(self, request: Mapping[str, Any]) -> dict[str, Any]:
        return self._adapter().validate_request(self.operation_id, request)

    def validate(self, request: Mapping[str, Any]) -> dict[str, Any]:
        return self.validate_request(request)

    def execute(self, frame: Any, request: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._adapter().execute(frame, request).payload

    def validate_result(self, result: Mapping[str, Any]) -> None:
        self._adapter().validate_result(self.operation_id, result)

    def execute_with_context(self, frame: Any, request: Mapping[str, Any], *, project_root=None, revision=None):
        from .workflow_capability_adapters import (
            WorkflowCapabilityExecution,
            get_workflow_capability_adapter,
        )

        from ..research_contracts import validated_input

        if not isinstance(request, Mapping) or request.get("operation_id") != self.operation_id:
            raise WorkflowCapabilityRegistryError(f"request operation_id must be {self.operation_id!r}")
        adapter = get_workflow_capability_adapter(self.adapter_key)
        normalized = (adapter.validate_request(self.operation_id, request) if revision is None
                      else validated_input(adapter, request, revision))
        if normalized.get("operation_id") != self.operation_id:
            raise WorkflowCapabilityRegistryError("Request normalization changed the operation_id")
        if self.operation_id == "prediction.native_forest_apply":
            from ..services.native_prediction_apply import execute_saved_forest

            if project_root is None:
                raise WorkflowCapabilityRegistryError("FOREST_APPLY_PROJECT_REQUIRED: use the shared project workflow executor")
            execution = execute_saved_forest(project_root, frame, normalized)
        else:
            execution = adapter.execute(frame, normalized)
        if not isinstance(execution, WorkflowCapabilityExecution):
            raise WorkflowCapabilityRegistryError(
                f"workflow capability {self.operation_id} adapter returned an invalid execution"
            )
        adapter.validate_result(self.operation_id, execution.payload)
        if self.produces_dataset:
            if execution.output_frame is None:
                raise WorkflowCapabilityRegistryError(
                    f"workflow capability {self.operation_id} declares a dataset but returned no frame"
                )
            if execution.dataset_kind != self.dataset_kind:
                raise WorkflowCapabilityRegistryError(
                    f"workflow capability {self.operation_id} returned dataset kind "
                    f"{execution.dataset_kind!r}, expected {self.dataset_kind!r}"
                )
            if execution.payload.get("dataset_kind") != self.dataset_kind:
                raise WorkflowCapabilityRegistryError(
                    f"workflow capability {self.operation_id} payload dataset kind is inconsistent"
                )
        elif self.operation_id == "quant.replay":
            if execution.output_frame is None or execution.dataset_kind is not None:
                raise WorkflowCapabilityRegistryError("quant.replay requires a local ledger, not a produced dataset")
        elif execution.output_frame is not None or execution.dataset_kind is not None:
            raise WorkflowCapabilityRegistryError(
                f"workflow capability {self.operation_id} is not a dataset producer"
            )
        return normalized, execution


class WorkflowCapabilityRegistry:
    """Immutable-by-convention registry with duplicate and adapter checks."""

    def __init__(self, operations: Mapping[str, WorkflowCapabilityOperation]):
        values = dict(operations)
        if set(values) != {operation.operation_id for operation in values.values()}:
            raise WorkflowCapabilityRegistryError("workflow capability registry keys must match operation ids")
        self._operations = values

    def operation_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._operations))

    def require(self, operation_id: str) -> WorkflowCapabilityOperation:
        try:
            return self._operations[operation_id]
        except KeyError as exc:
            raise WorkflowCapabilityRegistryError(
                f"unknown workflow capability operation: {operation_id}"
            ) from exc


def _live_declarations() -> tuple[dict[str, Any], ...]:
    """Read every public source registry and derive this seam's entries."""

    from ..statistical_tests import TEST_FAMILIES
    from ..engine.packs.builtin_declarations import BUILTIN_PACK_DECLARATIONS
    from ..engine.capabilities import build_capabilities
    from ..native_research import NATIVE_RESEARCH_OPERATIONS

    manifest = build_capabilities(bootstrap_packs=False)
    declarations: list[dict[str, Any]] = []
    for family, contract in sorted(TEST_FAMILIES.items()):
        declarations.append({
            "operation_id": f"test.{family}",
            "kind": "statistical_test",
            "summary": contract.summary,
            "adapter_key": "statistical_test",
            "produces_dataset": False,
        })
    for entry in manifest["prediction_models"]:
        key = str(entry["key"])
        declarations.append({
            "operation_id": f"prediction.{key}",
            "kind": "prediction_model",
            "summary": (
                f"{str(entry['description']).rstrip('.')}. Execute the bounded "
                "out-of-sample prediction protocol."
            ),
            "adapter_key": "prediction_model",
            "produces_dataset": False,
            "accepted_dataset_kinds": (
                "derived_data",
                "prepared_data",
                "prediction_training_data",
            ),
        })
    for entry in manifest["sampling_methods"]:
        key = str(entry["key"])
        declarations.append({
            "operation_id": f"resample.{key}",
            "kind": "data_preparation",
            "summary": f"Resample prediction-training data with {entry['label']}.",
            "adapter_key": "resampling",
            "produces_dataset": True,
            "dataset_kind": "prediction_training_data",
            "accepted_dataset_kinds": ("derived_data", "prepared_data"),
        })
    for entry in manifest["imputation_methods"]:
        key = str(entry["key"])
        declarations.append({
            "operation_id": f"imputation.{key}",
            "kind": "data_preparation",
            "summary": str(entry["description"]),
            "adapter_key": "imputation",
            "produces_dataset": True,
            "dataset_kind": "prepared_data",
            "accepted_dataset_kinds": ("derived_data", "prepared_data"),
        })
    from .network_capability import SUMMARY as NETWORK_SUMMARY

    declarations.append({
        "operation_id": "network.centrality",
        "kind": "network_analysis",
        "summary": NETWORK_SUMMARY,
        "adapter_key": "network",
        "produces_dataset": False,
        "accepted_dataset_kinds": ("derived_data", "prepared_data"),
    })
    model_entries = list(manifest["model_types"])
    model_entry_keys = {str(entry.get("key")) for entry in model_entries}
    for pack in BUILTIN_PACK_DECLARATIONS:
        if pack.model_type.startswith("time_series.") and pack.model_type not in model_entry_keys:
            model_entries.append({"key": pack.model_type})
            model_entry_keys.add(pack.model_type)

    from .workflow_capability_adapters import (
        get_workflow_capability_adapter,
        has_adapter_schema,
    )

    for entry in model_entries:
        key = str(entry["key"])
        if key != "auto" and not key.startswith("time_series."):
            continue
        adapter_key = "auto_model" if key == "auto" else key.removeprefix("time_series.")
        try:
            get_workflow_capability_adapter(adapter_key)
            if not has_adapter_schema(adapter_key):
                raise KeyError(adapter_key)
        except KeyError as exc:
            raise WorkflowCapabilityRegistryError(
                f"{key} has no declared generic workflow adapter"
            ) from exc
        declarations.append({
            "operation_id": f"model.{key}",
            "kind": "selector" if key == "auto" else "model_family",
            "summary": str(entry.get("description") or f"Execute {key} through its registered model pack."),
            "adapter_key": adapter_key,
            "produces_dataset": False,
            "accepted_dataset_kinds": ("derived_data", "prepared_data"),
        })
    declarations.extend({
        "operation_id": operation_id,
        "kind": operation.kind,
        "summary": operation.summary,
        "adapter_key": "native_research",
        "produces_dataset": operation.dataset_kind is not None,
        "dataset_kind": operation.dataset_kind,
        "accepted_dataset_kinds": ("derived_data", "prepared_data"),
    } for operation_id, operation in NATIVE_RESEARCH_OPERATIONS.items())
    unique: dict[str, dict[str, Any]] = {}
    for declaration in declarations:
        operation_id = declaration["operation_id"]
        if operation_id in unique:
            raise WorkflowCapabilityRegistryError(
                f"duplicate live workflow capability declaration: {operation_id}"
            )
        unique[operation_id] = declaration
    return tuple(unique[key] for key in sorted(unique))


def declared_workflow_capability_ids() -> tuple[str, ...]:
    return tuple(item["operation_id"] for item in _live_declarations())


def _output_schema(operation_id):
    return f"workbench.workflow-capability.{operation_id}/v1"


def validation_only_reason(operation_id, step):
    if step.capability_adapter and step.output_schema_ref != _output_schema(operation_id):
        return f"{operation_id} is for validation only. Select the registered operation to execute it."
    return None


def _require_binding(operation_id, step, declaration):
    if (not declaration or step.capability_adapter != declaration["adapter_key"]
            or step.capability_kind != declaration["kind"] or not step.consumes_input_frame
            or step.produced_dataset_kind != declaration.get("dataset_kind")
            or step.produces_dataset != declaration.get("produces_dataset", False)
            or step.accepted_dataset_kinds != tuple(declaration.get("accepted_dataset_kinds", ()))
            or step.column_extractor_key != "workflow_capability" or step.semantic_validator_key != "workflow_capability"
            or validation_only_reason(operation_id, step) or step.dispatcher_key != WORKFLOW_CAPABILITY_DISPATCHER):
        raise WorkflowCapabilityRegistryError(
            f"workflow capability contract changed: {operation_id}. Regenerate the step from its live declaration."
        )


def validate_capability_entries(entries, previous):
    declarations = None
    for name, step in entries.items():
        prior = previous.get(name)
        if prior is step or not (step.capability_adapter or prior and prior.capability_adapter):
            continue
        if declarations is None:
            declarations = {row["operation_id"]: row for row in _live_declarations()}
        if name not in declarations and prior is None and any(previous.get(key) is step for key in declarations):
            continue
        _require_binding(name, step, declarations.get(name))


def _project_operation(declaration):
    from .workflow_capability_adapters import workflow_capability_request_schema

    operation_id = str(declaration["operation_id"])
    adapter_key = str(declaration["adapter_key"])
    return WorkflowCapabilityOperation(
        operation_id=operation_id,
        kind=str(declaration["kind"]),
        summary=str(declaration["summary"]),
        adapter_key=adapter_key,
        request_schema=workflow_capability_request_schema(adapter_key, operation_id=operation_id),
        output_schema_ref=_output_schema(operation_id),
        produces_dataset=bool(declaration.get("produces_dataset", False)),
        dataset_kind=declaration.get("dataset_kind"),
        accepted_dataset_kinds=tuple(declaration.get("accepted_dataset_kinds", ())),
    )


class ExecutionCapabilities:
    """Resolve live typed operations on demand within one execution, without retaining any frames."""

    def __init__(self):
        self._revision = None
        self._declarations = {}
        self._operations = {}

    def require(self, operation_id: str) -> WorkflowCapabilityOperation:
        from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS as steps

        revision = steps.revision
        if revision != self._revision:
            self._declarations = {item["operation_id"]: item for item in _live_declarations()}
            self._operations.clear()
            self._revision = revision
        if operation_id not in self._operations:
            declaration = self._declarations.get(operation_id)
            step = steps.get(operation_id)
            if not declaration or not step:
                raise WorkflowCapabilityRegistryError(f"unknown workflow capability operation: {operation_id}")
            _require_binding(operation_id, step, declaration)
            self._operations[operation_id] = _project_operation(declaration)
        return self._operations[operation_id]


def _build_registry() -> WorkflowCapabilityRegistry:
    operations = {item["operation_id"]: _project_operation(item) for item in _live_declarations()}
    return WorkflowCapabilityRegistry(operations)


def workflow_capability_registry() -> WorkflowCapabilityRegistry:
    return _build_registry()


def workflow_capability_step_contracts() -> dict[str, Any]:
    """Project the live adapter declarations into workflow step contracts."""

    from ..contracts.workflow.contracts import StepSpecContract
    from ..native_research import NATIVE_RESEARCH_OPERATIONS

    contracts: dict[str, StepSpecContract] = {}
    for operation in workflow_capability_registry()._operations.values():
        publishes_lineage = operation.produces_dataset or operation.operation_id in NATIVE_RESEARCH_OPERATIONS
        contracts[operation.operation_id] = StepSpecContract(
            summary=operation.summary,
            fields={
                "input_mode": "How the data reaches the method; only the whole dataset (frame) runs.",
                "column_bindings": "Which columns of the dataset play which role.",
                "options": "Settings for this method: plain values only; code, formulas, paths and callbacks are refused.",
            },
            required=("input_mode", "column_bindings", "options"),
            field_types={"input_mode": "string", "column_bindings": "object", "options": "object"},
            field_enums={"input_mode": ("frame",)},
            field_schemas={
                "column_bindings": operation.request_schema["properties"]["column_bindings"],
                "options": operation.request_schema["properties"]["options"],
            },
            semantic_validator_key="workflow_capability",
            capability_adapter=operation.adapter_key,
            column_extractor_key="workflow_capability",
            output_schema_ref=operation.output_schema_ref,
            dispatcher_key=WORKFLOW_CAPABILITY_DISPATCHER,
            scope="typed workflow capability",
            risk_level="mutating" if publishes_lineage else "none",
            effect_level="mutation" if publishes_lineage else "read_only",
            reconciler_key=WORKFLOW_CAPABILITY_DISPATCHER,
            diff_builder_key="workflow_capability.diff.v1",
            verification_builder_key="workflow_capability.verification.v1",
            ui_description=operation.summary,
            capability_kind=operation.kind,
            natural_language_enabled=False,
            produces_dataset=operation.produces_dataset,
            produced_dataset_kind=operation.dataset_kind,
            accepted_dataset_kinds=operation.accepted_dataset_kinds,
            consumes_input_frame=True,
            replayable_by_recipe=False,
            top_level_exposure_note="Available as a typed step inside operation.multi_step; it is not a separate top-level Agent proposal.",
        )
    return contracts


__all__ = [
    "WORKFLOW_CAPABILITY_DISPATCHER",
    "WorkflowCapabilityOperation",
    "WorkflowCapabilityRegistry",
    "WorkflowCapabilityRegistryError",
    "declared_workflow_capability_ids",
    "workflow_capability_registry",
    "workflow_capability_step_contracts",
]
