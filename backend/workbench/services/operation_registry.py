"""Lazy executable definitions shared by every Workbench entry point."""

from __future__ import annotations

from collections.abc import Callable, MutableMapping
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from threading import RLock
from typing import Any

from ..research_specifications import EXPORTS, STANDALONE_OPERATIONS, StandaloneOperation
from .family_evidence import listed
from .operation_definitions import OperationDefinition, UnknownOperationError, is_rerun_operation, is_workflow_step_only
from .operation_schemas import (
    _workflow_step_operation_definition,
    _model_rerun_proposal_schema,
    _metadata_edit_proposal_schema,
    _validate_metadata_edit,
    _model_genesis_proposal_schema,
    _graph_fork_proposal_schema,
    _cast_proposal_schema,
    _code_execute_proposal_schema,
    _validate_code_execute,
    _validate_data_columns_cast,
    _model_rerun_editable_schema,
    _validate_model_rerun,
    _validate_model_genesis,
    _model_custom_proposal_schema,
    _validate_model_custom,
    _validate_graph_fork,
    _validate_data_column_cast,
)


def export_definition(operation, config):
    from jsonschema import Draft202012Validator
    from ..contracts.common.errors import OperationValidationError
    from ..refusals import refuse

    declaration = EXPORTS[operation]
    options = declaration.schema()
    validator = Draft202012Validator(options)

    def validate(target, preconditions, changes, *, validator=validator):
        error = next(validator.iter_errors(changes), None)
        if error:
            raise refuse(OperationValidationError, error.message, field="changes",
                         decide="Choose output settings declared for this export.")
        if not all(target.get(key) for key in ("run_id", "node_ref", "artifact_id")):
            raise refuse(OperationValidationError, "An export requires its registered source.", field="target",
                         decide="Select the registered source artifact.")
        if not preconditions.get("context_fingerprint") or not preconditions.get("active_head_run_id"):
            raise refuse(OperationValidationError, "An export requires its source fingerprint and active head.",
                         field="preconditions", decide="Refresh the source before confirming the export.")

    return OperationDefinition(**config, editable_schema=options, contract_owner="operation_registry",
        executor_key=operation, reconciler_key=operation, diff_builder_key="export.options",
        verification_builder_key="export.artifact", validator=validate)


@dataclass(frozen=True)
class _ProposalContract:
    build: Callable
    validate: Callable
    diff: str
    verification: str
    examples: tuple[str, ...] = ()
    editable: Callable | None = None
    executor: str | None = None
    targets_run: bool = False

    def bind(self, config):
        proposal = self.build()
        changes = proposal["properties"]["changes"]
        editable = self.editable(changes) if self.editable else deepcopy(changes)
        executor = self.executor or config["operation_id"]
        return OperationDefinition(
            **config, targets_run=self.targets_run, proposal_schema=proposal, editable_schema=editable,
            executor_key=executor, reconciler_key=executor, diff_builder_key=self.diff,
            verification_builder_key=self.verification, example_prompts=self.examples, validator=self.validate,
        )


def _metadata_fields(changes):
    editable = deepcopy(changes)
    editable.pop("description")
    editable["properties"]["labels"].pop("minProperties")
    return editable


def _patch_fields(changes):
    editable = deepcopy(changes)
    editable.pop("required")
    return editable


def _cast_fields(changes):
    editable = _patch_fields(changes)
    editable["properties"].pop("output_format", None)
    return editable


_PROPOSALS = {
    "model.rerun": _ProposalContract(
        _model_rerun_proposal_schema, _validate_model_rerun, "rerun.diff.v1", "rerun.verification.v1",
        ("Change the current model covariance from clustered to unadjusted, then rerun.",),
        editable=lambda _: _model_rerun_editable_schema(),
    ),
    "metadata.edit": _ProposalContract(
        _metadata_edit_proposal_schema, _validate_metadata_edit, "rerun.diff.v1", "rerun.verification.v1",
        ("把 region 的取值标上标签：1 是北方，2 是南方", "hours 里的 999 表示未回答，当作缺失值"),
        editable=_metadata_fields, executor="model.rerun", targets_run=True,
    ),
    "model.genesis": _ProposalContract(
        _model_genesis_proposal_schema, _validate_model_genesis, "genesis.diff.v1", "genesis.verification.v1",
    ),
    "graph.fork": _ProposalContract(
        _graph_fork_proposal_schema, _validate_graph_fork, "none", "fork.verification.v1",
        ("Create a new branch from the current node so I can test another robust standard-error specification.",),
    ),
    "data.column.cast": _ProposalContract(
        partial(_cast_proposal_schema, batch=False), _validate_data_column_cast,
        "data.schema_diff.v1", "data.column_cast.verification.v1",
        ("Cast the age column in the current dataset node to numeric.",),
        editable=_cast_fields,
    ),
    "data.columns.cast": _ProposalContract(
        partial(_cast_proposal_schema, batch=True), _validate_data_columns_cast,
        "data.schema_diff.v1", "data.column_cast.verification.v1",
        ("Cast both the age and income columns in the current dataset node to numeric.",
         "Cast region to string and wage to numeric."),
        editable=_cast_fields,
    ),
    "code.execute": _ProposalContract(
        _code_execute_proposal_schema, _validate_code_execute, "data.schema_diff.v1",
        "data.column_cast.verification.v1", editable=_patch_fields,
    ),
}


def _standalone_definition(operation, declaration, step):
    config = {"operation_id": operation, **vars(declaration)}
    if factory := _PROPOSALS.get(operation):
        return factory.bind(config)
    if operation == "model.custom":
        editable = step.to_schema()
        return OperationDefinition(
            **config, proposal_schema=_model_custom_proposal_schema(deepcopy(editable)), editable_schema=editable,
            executor_key=step.dispatcher_key or "", reconciler_key=step.reconciler_key or "",
            diff_builder_key=step.diff_builder_key or "", verification_builder_key=step.verification_builder_key or "",
            validator=_validate_model_custom,
        )
    if operation == "operation.multi_step":
        from ..contracts.workflow.proposal import workflow_proposal_schema, validate_workflow_operation
        from ..contracts.workflow.registry import workflow_step_vocabulary

        proposal = workflow_proposal_schema()
        return OperationDefinition(
            **config, proposal_schema=proposal, editable_schema=deepcopy(proposal["properties"]["changes"]),
            contract_owner="operation_registry", vocabulary_builder=workflow_step_vocabulary,
            executor_key=operation, reconciler_key=operation, diff_builder_key="workflow.diff.v1",
            verification_builder_key="workflow.verification.v1",
            example_prompts=(
                "Summarize every variable by year, then correlate them, then regress spending on the demographic shares.",
            ),
            validator=validate_workflow_operation,
        )
    if operation in EXPORTS:
        return export_definition(operation, config)
    raise UnknownOperationError(f"No proposal contract for {operation}")


class _OperationIndex(MutableMapping):
    """Freeze live declarations at registration. Materialize each selected schema once per registry."""

    def __init__(self, steps):
        self._resolve = RLock()
        self.steps = dict(steps)
        self.entries = {(op, "v1"): declaration for op, declaration in STANDALONE_OPERATIONS.items()}
        for op, step in self.steps.items():
            if op in {"model.genesis", "model.custom"}:
                continue
            if not step.dispatcher_key:
                raise ValueError(f"workflow step {op} has no dispatcher key")
            if (op, "v1") in self.entries:
                raise ValueError(f"operation already registered: {op}")
            self.entries[op, "v1"] = step

    def __iter__(self):
        return iter(self.entries)

    def __len__(self):
        return len(self.entries)

    def __contains__(self, key):
        return key in self.entries

    def __delitem__(self, key):
        del self.entries[key]

    def __setitem__(self, key, value):
        self.entries[key] = value

    def __getitem__(self, key):
        info = self.entries[key]
        if isinstance(info, OperationDefinition):
            return info
        with self._resolve:
            info = self.entries[key]
            if isinstance(info, OperationDefinition):
                return info
            operation, _ = key
            if isinstance(info, StandaloneOperation):
                definition = _standalone_definition(operation, info, self.steps.get(operation))
            else:
                definition = _workflow_step_operation_definition(operation, info)
            self.entries[key] = definition
            return definition


class OperationRegistry:
    """Executable operation definitions resolved from Workbench declarations."""

    def __init__(self) -> None:
        from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

        self._definitions = _OperationIndex(WORKFLOW_STEP_SPEC_CONTRACTS)

    def declarations(self):
        return self._definitions.entries.items()

    def catalog_entries(self, version="v1", *, only=None):
        if only is not None:
            info = self._definitions.entries.get((only, version))
            if info is not None:
                yield only, version, info, self._definitions.steps.get(only)
            return
        for (operation, current), info in sorted(self.declarations()):
            if current == version:
                yield operation, current, info, self._definitions.steps.get(operation)

    def register(self, definition: OperationDefinition) -> None:
        key = (definition.operation_id, definition.operation_version)
        if key in self._definitions:
            raise ValueError(f"operation already registered: {definition.operation_id}")
        self._definitions[key] = definition

    def versions(self, operation_id: str) -> set[str]:
        """The registered versions of one operation."""
        return {version for registered, version in self._definitions if registered == operation_id}

    def operation_ids(self) -> list[str]:
        """Registered operation identities, for tool schemas and UI enums."""
        return sorted({operation_id for operation_id, _version in self._definitions})

    def capabilities(self, *, scope: str | None = None) -> list[dict[str, Any]]:
        """Resolve only the operation definitions in this public projection."""
        definitions = (self._definitions[key] for key, info in sorted(self.declarations())
                       if scope is None or info.scope == scope)
        return [
            {
                "operation_id": definition.operation_id,
                "operation_version": definition.operation_version,
                "effect_level": definition.effect_level,
                "scope": definition.scope,
                "scope_requirements": list(definition.scope_requirements),
                "risk_level": definition.risk_level,
                "risk_authorization_policy": definition.risk_authorization_policy,
                "confirmation_policy": definition.confirmation_policy,
                "proposal_schema": definition.proposal_schema,
                "editable_schema": definition.editable_schema,
                "executor": definition.executor_key,
                "reconciler": definition.reconciler_key,
                "diff_builder": definition.diff_builder_key,
                "verification_builder": definition.verification_builder_key,
                "ui_description": definition.ui_description,
                "example_prompts": list(definition.example_prompts),
                "natural_language_enabled": definition.natural_language_enabled,
            }
            for definition in definitions
        ]

    def requires_workflow(self, name: object) -> bool:
        """An operation that is only available inside a workflow in this registry."""
        from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

        return (isinstance(name, str) and name in WORKFLOW_STEP_SPEC_CONTRACTS
                and name not in self.natural_language_operation_ids())

    def natural_language_operation_ids(
        self,
        *,
        scope_requirements: tuple[str, ...] = (),
    ) -> list[str]:
        return sorted(name for name, _ in self.language_operations(scope_requirements))

    def language_operations(self, scope):
        required = frozenset(scope)
        return ((name, info) for (name, _), info in self.declarations()
                if info.natural_language_enabled and required.issubset(info.scope_requirements)
                and not is_workflow_step_only(info))


    def require(self, operation_id: str, operation_version: str = "v1") -> OperationDefinition:
        try:
            return self._definitions[(operation_id, operation_version)]
        except KeyError as exc:
            versions = sorted(version for name, version in self._definitions if name == operation_id)
            raise UnknownOperationError(
                f"operation is not registered: {operation_id}@{operation_version}; "
                f"registered versions: {listed(versions, 8) or 'none'}. "
                "Use a registered version; do not change the operation to repair a version typo."
            ) from exc
