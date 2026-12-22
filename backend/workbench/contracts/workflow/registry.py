"""Own the live workflow registry and its derived publication views."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ...contracts.common.errors import OperationValidationError
from .contracts import (
    StepSpecContract, SUPPORTED_STEP_OUTPUTS, _REPORTED_PERCENTILES, _STEP_ID_PATTERN,
)
from .declarations import base_workflow_step_contracts, _data_management_step_contracts

_compatibility_view_refresher: Callable[[], None] | None = None

STEP_LINE_FORM = ("changes may also be text, one step per line: <step_id>: <operation_id> field=value ... "
                  "after=<step>,<step> from=<step>. List fields take comma-separated items, nested fields are "
                  "dotted (model_options.group=arm), and a value starting with [ { or \" is JSON.")


def _validate_workflow_step_entry(
    operation_id: str,
    contract: StepSpecContract,
) -> None:
    if type(operation_id) is not str or not operation_id.strip():
        raise ValueError("workflow step operation_id must be a non-empty string")
    if not isinstance(contract, StepSpecContract):
        raise TypeError("workflow step registry values must be StepSpecContract instances")


class WorkflowStepContractRegistry(dict[str, StepSpecContract]):
    """Live workflow declarations with synchronized derived projections."""

    revision = 0

    def __init__(
        self,
        initial: Mapping[str, StepSpecContract] | None = None, *, include_builtins=False,
    ) -> None:
        values = dict(initial or {})
        for operation_id, contract in values.items():
            _validate_workflow_step_entry(operation_id, contract)
        validate_capability_entries(values, {})
        if include_builtins:
            for group in (base_workflow_step_contracts(), p7_workflow_step_contracts(), workflow_capability_step_contracts(),
                          _with_postestimation_field_schemas(postestimation_step_contracts()), _data_management_step_contracts()):
                for name, step in group.items():
                    _validate_workflow_step_entry(name, step)
                    if name in values:
                        raise ValueError(f"Declare the workflow step {name} in only one operation registry.")
                    values[name] = step
        super().__init__(values)

    def resolve(self, operation_id):
        from ...research_contracts import ResearchContract

        step = self[operation_id]
        adapter = pack = model_preflight = None
        if step.capability_adapter:
            from ...services.workflow_capability_adapters import get_workflow_capability_adapter

            adapter = get_workflow_capability_adapter(step.capability_adapter)
        if "p7.pack" in (step.semantic_validator_key, step.column_extractor_key):
            from ...services.pack_registry import p7_pack_registry

            pack = p7_pack_registry.get(operation_id)
        if step.produces_model_branches:
            from ...design_precheck import check_model_inputs

            model_preflight = check_model_inputs
        return ResearchContract(operation_id, step, adapter=adapter, pack=pack, revision=self.revision,
                                model_preflight=model_preflight)

    def __setitem__(self, operation_id: str, contract: StepSpecContract) -> None:
        _validate_workflow_step_entry(operation_id, contract)
        validate_capability_entries({operation_id: contract}, self)
        super().__setitem__(operation_id, contract)
        _refresh_workflow_contract_views()

    def __delitem__(self, operation_id: str) -> None:
        super().__delitem__(operation_id)
        _refresh_workflow_contract_views()

    def update(
        self,
        *args: Mapping[str, StepSpecContract],
        **kwargs: StepSpecContract,
    ) -> None:
        values = dict(*args, **kwargs)
        for operation_id, contract in values.items():
            _validate_workflow_step_entry(operation_id, contract)
        validate_capability_entries(values, self)
        super().update(values)
        _refresh_workflow_contract_views()

    def __ior__(self, other):
        self.update(other)
        return self

    def setdefault(self, key, default=None):
        if key not in self:
            self[key] = default
        return self[key]

    def pop(self, key, *default):
        present = key in self
        value = super().pop(key, *default)
        if present:
            _refresh_workflow_contract_views()
        return value

    def popitem(self):
        item = super().popitem()
        _refresh_workflow_contract_views()
        return item

    def clear(self):
        super().clear()
        _refresh_workflow_contract_views()


def _refresh_workflow_contract_views() -> None:
    """Refresh every compatibility projection from the live declaration map."""

    global _ALLOWED_SPEC_FIELDS
    global STEP_CONSUMES_INPUT_FRAME
    global STEP_PRODUCES_DATASET
    global STEP_REPLAYABLE_BY_RECIPE
    global WORKFLOW_STEP_OPERATIONS

    WORKFLOW_STEP_SPEC_CONTRACTS.revision += 1
    WORKFLOW_STEP_OPERATIONS = tuple(WORKFLOW_STEP_SPEC_CONTRACTS)
    _ALLOWED_SPEC_FIELDS = {
        operation_id: contract.allowed
        for operation_id, contract in WORKFLOW_STEP_SPEC_CONTRACTS.items()
    }
    STEP_PRODUCES_DATASET = frozenset(
        operation_id
        for operation_id, contract in WORKFLOW_STEP_SPEC_CONTRACTS.items()
        if contract.produces_dataset
    )
    STEP_CONSUMES_INPUT_FRAME = frozenset(
        operation_id
        for operation_id, contract in WORKFLOW_STEP_SPEC_CONTRACTS.items()
        if contract.consumes_input_frame
    )
    STEP_REPLAYABLE_BY_RECIPE = frozenset(
        operation_id
        for operation_id, contract in WORKFLOW_STEP_SPEC_CONTRACTS.items()
        if contract.replayable_by_recipe
    )
    if _compatibility_view_refresher is not None:
        _compatibility_view_refresher()


def register_workflow_step(operation_id: str, contract: StepSpecContract) -> None:
    """Register one workflow step and refresh all declaration projections."""

    WORKFLOW_STEP_SPEC_CONTRACTS[operation_id] = contract


def workflow_step_operations() -> tuple[str, ...]:
    """Return the current operation IDs from the live step registry."""

    return tuple(WORKFLOW_STEP_SPEC_CONTRACTS)


def workflow_step_vocabulary(*, detailed_steps: tuple[str, ...] | None = None) -> dict[str, Any]:
    """The composable-step vocabulary, for publication to a planning agent.

    Read before a plan is written, this is what makes the difference between
    composing against real field names and guessing at them. An explicit
    selection keeps all index entries but only builds the requested details.
    """

    selected = None if detailed_steps is None else frozenset(detailed_steps)

    return {
        "step_operations": {
            operation_id: (contract.to_payload() if selected is None or operation_id in selected
                           else {"summary": contract.summary, "required": list(contract.required)})
            for operation_id, contract in WORKFLOW_STEP_SPEC_CONTRACTS.items()
        },
        "reported_percentiles": list(_REPORTED_PERCENTILES),
        "step_id_pattern": _STEP_ID_PATTERN.pattern,
        "source": {
            "purpose": (
                "A step reads the workflow target unless its spec declares `source`, the table an "
                "earlier step produced."
            ),
            "shape": {
                "from_step": "that earlier step_id in this plan",
                "output": "which of its outputs, from the values below",
            },
            "outputs": sorted(SUPPORTED_STEP_OUTPUTS),
            "produced_by": sorted(STEP_PRODUCES_DATASET),
            "declarable_by": sorted(STEP_CONSUMES_INPUT_FRAME),
            "semantics": (
                "from_step names a producer listed here. A source is also a dependency: the step runs "
                "after its producer and is blocked, never run on the original table, if it fails. A step "
                "has one source, an object, never a list. Without one it reads the target, unless the "
                "producers its depends_on names all lie in one producer's lineage (a chain): it then reads "
                "the last of them and the proposal shows the filled source. Two independent produced "
                "tables need one step that combines them, read by the next."
            ),
        },
        "ordering": (
            "Steps form a DAG via `depends_on` (step_ids) and run in topological "
            "order. A step whose dependency failed is blocked, never skipped."
        ),
        "line_form": STEP_LINE_FORM,
    }


def workflow_dispatcher_key(operation_id: str) -> str:
    """Return the trusted runtime key published by one step contract."""

    contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation_id)
    if contract is None or not contract.dispatcher_key:
        raise OperationValidationError(
            f"workflow step operation has no trusted dispatcher: {operation_id!r}"
        )
    return contract.dispatcher_key


def _set_compatibility_view_refresher(refresher: Callable[[], None]) -> None:
    """Keep the legacy facade's bound views current without importing it."""

    global _compatibility_view_refresher
    _compatibility_view_refresher = refresher
    refresher()


def _with_postestimation_field_schemas(contracts: Mapping[str, StepSpecContract]) -> dict[str, StepSpecContract]:
    """Attach the field schemas the post-estimation declaration publishes, such as level's confidence marker."""

    from dataclasses import replace

    from ...contracts.model.postestimation_steps import FIELD_SCHEMAS

    return {operation_id: replace(contract, field_schemas={
        **{name: dict(schema) for name, schema in FIELD_SCHEMAS.items() if name in contract.fields},
        **contract.field_schemas})
        for operation_id, contract in contracts.items()}


from ...services.pack_registry import p7_workflow_step_contracts  # noqa: E402
from ...services.workflow_capability_registry import validate_capability_entries, workflow_capability_step_contracts  # noqa: E402
from ...postestimation.workflow_steps import postestimation_step_contracts  # noqa: E402

WORKFLOW_STEP_SPEC_CONTRACTS = WorkflowStepContractRegistry(include_builtins=True)
_refresh_workflow_contract_views()
