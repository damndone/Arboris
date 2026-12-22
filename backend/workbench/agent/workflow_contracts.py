"""Compatibility imports for server-owned composed workflow contracts.

Behavior lives in the Workbench workflow contracts. The registry alone owns live
operation declarations and republishes its immutable compatibility views here.
"""
from __future__ import annotations

from .workflow_contract_parts import registry as _registry
from .workflow_contract_parts.contracts import (
    GENESIS_RUN_LEVEL_FIELDS, NOTEBOOK_GENESIS_MODEL_PARAMS,
    SUPPORTED_STEP_OUTPUTS, WORKFLOW_OPERATION_ID, WORKFLOW_OPERATION_VERSION,
    WORKFLOW_TEMPLATE,
)
from ..contracts.common.errors import OperationValidationError
from .workflow_contract_parts.contracts import (
    StepSpecContract,
    pack_step_contract,
)
from .workflow_contract_parts.declarations import (
    _string_list_field_schema,
    _data_management_step_contracts,
)
from .workflow_contract_parts.registry import (
    WorkflowStepContractRegistry,
    register_workflow_step,
    workflow_step_operations,
    workflow_step_vocabulary,
    workflow_dispatcher_key,
)
from .workflow_contract_parts.validation import (
    genesis_run_params,
    validate_model_genesis_spec,
    _validate_step_spec,
    _schema_value_matches,
    _validate_declared_field_types,
)
from .workflow_contract_parts.graph import (
    workflow_compilation,
    _spec_columns,
    _spec_columns as step_input_columns,
    validate_workflow_steps,
    _topological_order,
)
from .workflow_contract_parts.proposal import (
    workflow_authorization,
    workflow_proposal_schema,
    validate_workflow_operation,
)
from .workflow_contract_parts.registry import WORKFLOW_STEP_SPEC_CONTRACTS
from ..notebook.artifacts import notebook_workflow_capability_ids


def _refresh_compatibility_views() -> None:
    """Bind each legacy view to the exact object published by its owner."""

    global WORKFLOW_STEP_OPERATIONS, _ALLOWED_SPEC_FIELDS
    global STEP_CONSUMES_INPUT_FRAME, STEP_PRODUCES_DATASET, STEP_REPLAYABLE_BY_RECIPE
    WORKFLOW_STEP_OPERATIONS = _registry.WORKFLOW_STEP_OPERATIONS
    _ALLOWED_SPEC_FIELDS = _registry._ALLOWED_SPEC_FIELDS
    STEP_CONSUMES_INPUT_FRAME = _registry.STEP_CONSUMES_INPUT_FRAME
    STEP_PRODUCES_DATASET = _registry.STEP_PRODUCES_DATASET
    STEP_REPLAYABLE_BY_RECIPE = _registry.STEP_REPLAYABLE_BY_RECIPE


_registry._set_compatibility_view_refresher(_refresh_compatibility_views)

__all__ = [
    "STEP_CONSUMES_INPUT_FRAME",
    "STEP_PRODUCES_DATASET",
    "STEP_REPLAYABLE_BY_RECIPE",
    "SUPPORTED_STEP_OUTPUTS",
    "WORKFLOW_OPERATION_ID",
    "WORKFLOW_OPERATION_VERSION",
    "WORKFLOW_STEP_OPERATIONS",
    "WORKFLOW_STEP_SPEC_CONTRACTS",
    "WORKFLOW_TEMPLATE",
    "StepSpecContract",
    "WorkflowStepContractRegistry",
    "pack_step_contract",
    "register_workflow_step",
    "validate_workflow_operation",
    "validate_workflow_steps",
    "workflow_authorization",
    "workflow_proposal_schema",
    "workflow_step_operations",
    "workflow_step_vocabulary",
    "workflow_dispatcher_key",
]
