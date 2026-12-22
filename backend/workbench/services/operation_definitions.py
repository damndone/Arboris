"""Operation definitions: the declaration dataclass, rerun and workflow-step classification, and the registry's errors."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..contracts.common.errors import OperationRecordTransitionError


class UnknownOperationError(RuntimeError):
    """Raised when an agent proposes an operation that is not registered."""


OperationValidator = Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], None]


@dataclass(frozen=True)
class OperationDefinition:
    operation_id: str
    operation_version: str = "v1"
    effect_level: str = "mutation"
    scope_requirements: tuple[str, ...] = ()
    scope: str = ""
    risk_level: str = "mutating"
    confirmation_policy: str = "required"
    proposal_schema: dict[str, Any] = field(default_factory=dict)
    editable_schema: dict[str, Any] = field(default_factory=dict)
    contract_owner: str = "lineage"
    targets_run: bool = False
    vocabulary_builder: Callable[[], dict[str, Any]] | None = None
    executor_key: str = ""
    reconciler_key: str = ""
    diff_builder_key: str = ""
    verification_builder_key: str = ""
    ui_description: str = ""
    example_prompts: tuple[str, ...] = ()
    natural_language_enabled: bool = False
    validator: OperationValidator | None = None

    @property
    def risk_authorization_policy(self) -> str:
        """Return the backend policy implied by the registry risk level."""

        return "explicit_single_use" if self.risk_level == "high" else "none"

    @property
    def requires_risk_authorization(self) -> bool:
        return self.risk_level == "high"

    def validate(
        self,
        *,
        target: dict[str, Any],
        preconditions: dict[str, Any],
        changes: dict[str, Any],
    ) -> None:
        if self.validator is not None:
            self.validator(target, preconditions, changes)


WORKFLOW_STEP_DISPATCHER_PREFIX = "workbench.agent.workflow_runtime."


RERUN_OPERATIONS = frozenset({"model.rerun", "metadata.edit"})
SERVER_BOUND_CONTEXT = RERUN_OPERATIONS | {"graph.fork", "operation.multi_step", "data.columns.cast"}


def is_rerun_operation(operation_id: object) -> bool:
    return operation_id in RERUN_OPERATIONS


def is_workflow_step_only(definition) -> bool:
    """A step identity that only a composed workflow can execute.

    Such definitions carry a workflow-step dispatcher and require a workflow
    and step id; proposed on their own they failed validation or, after the
    user confirmed, execution. The Agent reaches them through
    operation.multi_step (a plan may have one step), which is the one path.
    """

    dispatcher = getattr(definition, "dispatcher_key", None) or getattr(definition, "executor_key", "")
    return dispatcher.startswith(WORKFLOW_STEP_DISPATCHER_PREFIX)
