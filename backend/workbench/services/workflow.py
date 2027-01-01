"""Server-owned compilation and execution contracts for step workflows."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping

from ..exploration_log import ExplorationLog
from ..research_contracts import workflow_fingerprint as _fingerprint
from ..contracts.common.errors import OperationValidationError, WorkflowExecutionError
from .workflow_state import (
    freeze_workflow,
    WORKFLOW_SCHEMA_VERSION, PERSISTED_STEP_OUTPUT, PERSISTED_MODEL_BRANCHES, MODEL_BRANCHES_PAYLOAD_KEY,
    WorkflowStep, WorkflowDraft, WorkflowStepResult, WorkflowStepState, WorkflowExecutionState, WorkflowStateStore,
)
from ..native_research import NATIVE_RESEARCH_OPERATIONS
from ..contracts.workflow.contracts import WORKFLOW_TEMPLATE
from ..contracts.workflow.graph import validate_workflow_steps
from ..refusals import refuse
from .calculation_outcome import refused_failure

if TYPE_CHECKING:
    from .workflow_timing import WorkflowTiming


class StepComputationFailed(WorkflowExecutionError):
    """A terminal computation failure with no uncertain publication or authorization.

    ``refused`` says the fit recorded why it could not be computed, rather than stopping for a technical reason.
    """

    def __init__(self, message: str, *, refused: bool = False) -> None:
        super().__init__(message)
        self.refused = refused


class WorkflowExecutor:
    """Execute a compiled workflow with fail-closed dependencies and resume."""

    def __init__(self, project_root: Path | str) -> None:
        self.project_root = Path(project_root)

    def execute(
        self,
        draft: WorkflowDraft,
        step_executor,
        *,
        prepare_pair: Callable[
            [WorkflowStep, WorkflowStep], dict[str, Callable[[], WorkflowStepResult]]
        ] | None = None,
        timing: WorkflowTiming | None = None,
    ) -> WorkflowExecutionState:
        store = WorkflowStateStore(self.project_root, draft.workflow_id)
        with store.execution():
            existing = store.current(draft)
            restored = {} if not existing or existing.status == "completed" else {
                key: step.restore() for key, step in existing.steps.items() if step.status == "completed"
            }
            if existing is not None:
                from .research_history import verify_workflow_reuse

                verify_workflow_reuse(self.project_root, draft, existing, restored=restored)
            freeze_workflow(self.project_root, draft, resumed=existing is not None)
            if existing is not None and existing.status == "completed":
                return existing
            log = ExplorationLog(self.project_root, workflow_id=draft.workflow_id)
            if existing is not None and existing.status == "running":
                self._recover_audit(log, draft, existing)
            state = self._execute_steps(store, draft, step_executor, prepare_pair, existing, log, restored)
            if state.status == "completed" and existing is None and timing is not None:
                timing.record(draft.workflow_id)
            return state

    def _recover_audit(self, log, draft, existing):
        saved = {row["event_id"]: row for row in log.read_events() if row.get("status") == "completed"}
        for step in draft.steps:
            checkpoint = existing.steps[step.step_id]
            if checkpoint.status != "completed":
                continue
            event = self._transition(draft, step, checkpoint, existing.steps)
            prior = saved.get(event["event_id"])
            if prior is None:
                log.append_event(event)
            elif any(prior.get(key) != value for key, value in event.items()):
                raise WorkflowExecutionError("the completed workflow audit conflicts with the checkpoint")

    def _execute_steps(self, store, draft, step_executor, prepare_pair, existing, log, completed_results):
        completed = {} if existing is None else {
            key: step for key, step in existing.steps.items() if step.status == "completed"
        }
        states = {
            step.step_id: completed.get(step.step_id) or WorkflowStepState(
                step_id=step.step_id, fingerprint=step.fingerprint,
            )
            for step in draft.steps
        }

        self._persist_state(store, draft, states, "running")

        prepared = {}
        for index, step in enumerate(draft.steps):
            current = states[step.step_id]
            if current.status in {"completed", "blocked"}:
                continue
            dependency_states = [states[dependency] for dependency in step.depends_on]
            if any(item.status != "completed" for item in dependency_states):
                raise WorkflowExecutionError(
                    f"workflow dependency is not complete for {step.step_id}"
                )

            running = WorkflowStepState(
                step_id=step.step_id,
                fingerprint=step.fingerprint,
                status="running",
            )
            states[step.step_id] = running
            self._persist_state(store, draft, states, "running")
            self._log_transition(log, draft, step, running, states)
            try:
                if prepare_pair is not None and not prepared and index + 1 < len(draft.steps):
                    following = draft.steps[index + 1]
                    if states[following.step_id].status == "pending" and all(
                        states[dependency].status == "completed" for dependency in following.depends_on
                    ):
                        prepared = prepare_pair(step, following)
                publish = prepared.pop(step.step_id, None)
                result = publish() if publish is not None else step_executor(step, completed_results)
                finished = WorkflowStepState.completed(step, result)
            except asyncio.CancelledError as exc:
                self._stop(store, log, draft, states, step, "cancelled", str(exc))
                raise
            except StepComputationFailed as exc:
                self._stop(store, log, draft, states, step, "failed", str(exc), continuing=True,
                           calculation=refused_failure(exc))
                continue
            except Exception as exc:
                return self._stop(store, log, draft, states, step, "failed", str(exc), calculation=refused_failure(exc))
            states[step.step_id] = finished
            completed_results[step.step_id] = result
            self._persist_state(store, draft, states, "running")
            self._log_transition(log, draft, step, finished, states)
        complete = all(item.status == "completed" for item in states.values())
        return self._persist_state(store, draft, states, "completed" if complete else "failed")

    def _stop(self, store, log, draft, states, step, status, error, *, continuing=False, calculation=None):
        stopped = WorkflowStepState(step.step_id, step.fingerprint, status, error=error, calculation=calculation)
        states[step.step_id] = stopped
        transitions = [(step, stopped)]
        for following in draft.steps:
            if states[following.step_id].status != "pending":
                continue
            if status == "cancelled":
                pending = WorkflowStepState(following.step_id, following.fingerprint, "cancelled",
                                            error="workflow_cancelled_before_execution")
            elif any(states[key].status in {"failed", "blocked"} for key in following.depends_on):
                pending = WorkflowStepState(following.step_id, following.fingerprint, "blocked",
                                            error="dependency failed or was blocked")
            else:
                continue
            states[following.step_id] = pending
            transitions.append((following, pending))
        state = self._persist_state(store, draft, states, "running" if continuing else status)
        for item, checkpoint in transitions:
            self._log_transition(log, draft, item, checkpoint, states)
        return state

    @staticmethod
    def _persist_state(store, draft, states, status):
        state = WorkflowExecutionState(
            workflow_id=draft.workflow_id,
            plan_fingerprint=draft.plan_fingerprint,
            status=status,
            steps=dict(states),
        )
        store.append(state)
        return state

    def _log_transition(self, log, draft, step, state, states) -> None:
        log.append_event(self._transition(draft, step, state, states))

    @staticmethod
    def _transition(draft, step, state, states):
        dependency_artifacts = [
            artifact_id
            for dependency in step.depends_on
            for artifact_id in states[dependency].artifact_ids
        ]
        source_artifact_ids = [str(draft.target["artifact_id"])]
        if step.operation_id in NATIVE_RESEARCH_OPERATIONS and "source" in step.spec:
            upstream = states.get(step.spec["source"]["from_step"])
            binding = upstream.produced_dataset if upstream is not None else None
            artifact_id = binding.get("artifact_id") if binding is not None else None
            source_artifact_ids = [artifact_id] if isinstance(artifact_id, str) and artifact_id else []
        return {
            "event_id": f"{step.step_id}:{state.status}:{str(state.fingerprint)[:16]}",
            "workflow_id": draft.workflow_id,
            "workflow_step_id": step.step_id,
            "operation_id": f"{step.operation_id}@{step.operation_version}",
            "spec_fingerprint": step.fingerprint,
            "source_artifact_ids": source_artifact_ids,
            "dependency_artifact_ids": dependency_artifacts,
            "row_counts": state.row_counts,
            "status": state.status,
            "error": state.error,
            "artifact_ids": list(state.artifact_ids),
            "dependency_fingerprints": [
                states[dependency].result_fingerprint
                or states[dependency].fingerprint
                for dependency in step.depends_on
            ],
        }


def _make_step(
    *,
    step_id: str,
    operation_id: str,
    depends_on: tuple[WorkflowStep, ...],
    spec: dict[str, Any],
    expected_artifacts: tuple[str, ...],
    operation_version: str | None = None,
) -> WorkflowStep:
    from ..data_operation_registry import get_data_operation

    declaration = get_data_operation(operation_id) if operation_id.startswith("data.") else None
    if operation_version is None:
        operation_version = declaration.operation_version if declaration else "v1"
    elif declaration:
        declaration.executor_for(operation_version)
    elif operation_version != "v1":
        raise ValueError(f"Unknown version of {operation_id}.")
    dependency_ids = tuple(step.step_id for step in depends_on)
    identity = {
        "schema_version": WORKFLOW_SCHEMA_VERSION,
        "step_id": step_id,
        "operation_id": operation_id,
        "operation_version": operation_version,
        "depends_on": list(dependency_ids),
        "dependency_fingerprints": [step.fingerprint for step in depends_on],
        "spec": spec,
        "expected_artifacts": list(expected_artifacts),
    }
    return WorkflowStep(
        step_id=step_id,
        operation_id=operation_id,
        operation_version=operation_version,
        depends_on=dependency_ids,
        spec=spec,
        expected_artifacts=expected_artifacts,
        fingerprint=_fingerprint(identity),
    )


def _plan_fingerprint(template, target, steps):
    return _fingerprint({
        "schema_version": WORKFLOW_SCHEMA_VERSION, "workflow_template": template,
        "target": dict(target), "steps": [step.to_dict() for step in steps],
    })


def frozen_workflow(snapshot):
    """Read an issued plan with its original step identities, regardless of later registry changes."""
    try:
        steps = {}
        for entry in snapshot["steps"]:
            step = _make_step(step_id=entry["step_id"], operation_id=entry["operation_id"],
                operation_version=entry["operation_version"],
                depends_on=tuple(steps[name] for name in entry["depends_on"]), spec=entry["spec"],
                expected_artifacts=tuple(entry["expected_artifacts"]))
            if step.step_id in steps or not step.step_id or entry != step.to_dict():
                raise ValueError("The frozen workflow step changed.")
            steps[step.step_id] = step
        target, template = snapshot["target"], snapshot["workflow_template"]
        ordered = tuple(steps.values())
        draft = WorkflowDraft(workflow_id=snapshot["workflow_id"], workflow_template=template, target=target,
            preconditions=snapshot["preconditions"], bindings=snapshot["bindings"], steps=ordered,
            plan_fingerprint=_plan_fingerprint(template, target, ordered))
        if not steps or snapshot != draft.to_dict():
            raise ValueError("The frozen workflow definition changed.")
        return draft
    except (KeyError, IndexError, TypeError, AttributeError, ValueError) as error:
        raise WorkflowExecutionError("The frozen workflow or its step identities changed.") from error


def recorded_step_spec(root, ref, artifact) -> dict[str, Any] | None:
    """The frozen request of the completed step that wrote this result; None when any part of the record differs."""
    from ..artifacts import read_json

    try:
        owner = artifact.payload["source"]
        workflow_id, step_id = owner["workflow_id"], owner["workflow_step_id"]
        store = WorkflowStateStore(root, workflow_id, create=False)
        path = store.path.with_suffix(".plan.json")
        if path.is_symlink() or path.stat().st_size > 2_000_000:
            return None
        workflow = frozen_workflow(read_json(path)["draft"])
        definition, = [step for step in workflow.steps if step.step_id == step_id]
        state = store.current(workflow)
        step = state.steps[step_id]
        named = {ref["artifact_id"], f"{ref['run_id']}:{ref['artifact_id']}"}
        if (step.status != "completed" or not named & set(step.artifact_ids)
                or artifact.sha256 not in (step.product_sha256, step.result_fingerprint)
                or definition.fingerprint != owner["workflow_step_fingerprint"]
                or definition.operation_id != owner["operation_id"]
                or workflow.target["run_id"] != owner["run_id"]):
            return None
        return definition.spec
    except (AttributeError, KeyError, OSError, TypeError, ValueError, WorkflowExecutionError):
        return None


def compile_workflow(
    *,
    workflow_id: str,
    target: Mapping[str, Any],
    preconditions: Mapping[str, Any],
    steps: Any,
    available_columns: list[str] | tuple[str, ...] | None = None,
    workflow_template: str = "agent-composed-v1",
) -> WorkflowDraft:
    """Compile an Agent-composed plan of arbitrary shape.

    The server owns the step KINDS and validates every spec with the same
    validators the manual UI uses; the plan's length, ordering and column
    choices belong to the request being answered, not to any one assignment.
    """

    if not isinstance(workflow_id, str) or not workflow_id.strip():
        raise refuse(OperationValidationError, "workflow_id must be a non-empty string", field="workflow_id",
                     decide="Use the identifier of the saved workflow or create a new workflow.")
    missing_target = {
        key for key in ("run_id", "node_ref", "artifact_id") if not target.get(key)
    }
    if missing_target:
        raise refuse(OperationValidationError, "workflow target missing: " + ", ".join(sorted(missing_target)),
                     field="target", decide="Select a registered dataset with its run, node and artifact.")
    if not preconditions.get("context_fingerprint"):
        raise refuse(OperationValidationError, "workflow source context_fingerprint is required",
                     field="preconditions.context_fingerprint", decide="Refresh the selected input before compiling.")

    from copy import deepcopy
    from ..research_contracts import current_compilation, structure_key
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    source = str(preconditions.get("source_artifact_fingerprint") or preconditions["context_fingerprint"])
    bindings = preconditions.get("data_input_bindings", {})
    scope = current_compilation()
    key = None
    if scope is not None:
        columns = None if available_columns is None else frozenset(map(str, available_columns))
        revision = WORKFLOW_STEP_SPEC_CONTRACTS.revision, columns, workflow_template
        key = structure_key([target, steps, source, bindings], revision)
    if key is not None and key in scope.plans:
        compiled, fingerprint = deepcopy(scope.plans[key])
    else:
        ordered = validate_workflow_steps(steps, available_columns=available_columns)
        compiled = _compile_steps(ordered, source, bindings)
        fingerprint = _plan_fingerprint(workflow_template, target, compiled)
        if key is not None:
            scope.plans[key] = deepcopy((compiled, fingerprint))
    return WorkflowDraft(workflow_id=workflow_id, workflow_template=workflow_template, target=dict(target),
                         preconditions=dict(preconditions), bindings={}, steps=compiled, plan_fingerprint=fingerprint)


def _compile_steps(ordered, source_artifact_fingerprint, bindings):
    compiled: dict[str, WorkflowStep] = {}
    for entry in ordered:
        binding = bindings.get(entry["step_id"])
        compiled[entry["step_id"]] = _make_step(
            step_id=entry["step_id"],
            operation_id=entry["operation_id"],
            depends_on=tuple(compiled[dep] for dep in entry["depends_on"]),
            spec={
                **entry["spec"],
                "source_artifact_fingerprint": source_artifact_fingerprint,
                **({"data_input_fingerprint": dict(binding)} if binding else {}),
            },
            expected_artifacts=tuple(entry["expected_artifacts"]),
        )
    return tuple(compiled.values())


def execute_workflow(
    project_root: Path | str,
    draft: WorkflowDraft,
    *,
    custom_step_executor=None,
) -> WorkflowExecutionState:
    """Execute a compiled workflow plan using native Workbench services.

    A custom capability gateway is opt-in and must already be bound to the
    existing authorization and containment lifecycle.
    """

    from .workflow_runtime import build_workflow_runtime
    from .workflow_timing import begin_workflow_timing

    root = Path(project_root).expanduser().resolve()
    observation = begin_workflow_timing(root, draft) if custom_step_executor is None else None
    timing = None

    def verify_source(context):
        nonlocal timing
        if observation is not None and observation.matches_source(context):
            timing = observation

    step_executor, prepare_pair = build_workflow_runtime(
        project_root, draft, custom_step_executor=custom_step_executor,
        on_source_resolved=verify_source if observation is not None else None,
    )
    return WorkflowExecutor(project_root).execute(
        draft, step_executor, prepare_pair=prepare_pair, timing=timing
    )


__all__ = [
    "PERSISTED_STEP_OUTPUT",
    "WORKFLOW_SCHEMA_VERSION",
    "WorkflowDraft",
    "WorkflowExecutionError",
    "WorkflowExecutionState",
    "WorkflowExecutor",
    "WorkflowStateStore",
    "WorkflowStepResult",
    "WorkflowStep",
    "compile_workflow",
    "execute_workflow",
]
