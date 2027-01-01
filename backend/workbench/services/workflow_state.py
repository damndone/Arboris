"""Workflow identities, records and checkpoint validation shared by every entry point."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Mapping

from ..contracts.common.errors import WorkflowExecutionError
from ..jsonl_store import append_jsonl_atomic, exclusive_jsonl_lock
from ..native_research_runtime import latest as journal_latest


WORKFLOW_SCHEMA_VERSION = "workflow.v1"

PERSISTED_STEP_OUTPUT = "produced_dataset"

PERSISTED_MODEL_BRANCHES = "model_branches"
MODEL_BRANCHES_PAYLOAD_KEY = "branches"


@dataclass(frozen=True)
class WorkflowStep:
    step_id: str
    operation_id: str
    operation_version: str
    depends_on: tuple[str, ...]
    spec: dict[str, Any]
    expected_artifacts: tuple[str, ...]
    fingerprint: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "operation_id": self.operation_id,
            "operation_version": self.operation_version,
            "depends_on": list(self.depends_on),
            "spec": self.spec,
            "expected_artifacts": list(self.expected_artifacts),
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True)
class WorkflowDraft:
    workflow_id: str
    workflow_template: str
    target: dict[str, Any]
    preconditions: dict[str, Any]
    bindings: dict[str, Any]
    steps: tuple[WorkflowStep, ...]
    plan_fingerprint: str
    status: str = "planned"

    def execution_binding(self):
        return {"workflow_id": self.workflow_id, "workflow_plan_fingerprint": self.plan_fingerprint,
                "workflow_step_count": len(self.steps)}

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": WORKFLOW_SCHEMA_VERSION,
            "workflow_id": self.workflow_id,
            "workflow_template": self.workflow_template,
            "target": self.target,
            "preconditions": self.preconditions,
            "bindings": self.bindings,
            "steps": [step.to_dict() for step in self.steps],
            "plan_fingerprint": self.plan_fingerprint,
            "status": self.status,
        }


@dataclass(frozen=True)
class WorkflowStepResult:
    """Bounded result returned by one workflow step executor."""

    artifact_ids: list[str] = field(default_factory=list)
    row_counts: dict[str, int] = field(default_factory=dict)
    empty_group_values: list[Any] = field(default_factory=list)
    result_fingerprint: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    restored_from_state: bool = False
    product_sha256: str | None = None
    calculation: dict[str, Any] | None = None


@dataclass(frozen=True)
class WorkflowStepState:
    step_id: str
    fingerprint: str
    status: str = "pending"
    artifact_ids: tuple[str, ...] = ()
    row_counts: dict[str, int] = field(default_factory=dict)
    error: str | None = None
    result_fingerprint: str | None = None
    produced_dataset: dict[str, Any] | None = None
    model_branches: list[dict[str, Any]] | None = None
    product_sha256: str | None = None
    calculation: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "fingerprint": self.fingerprint,
            "status": self.status,
            "artifact_ids": list(self.artifact_ids),
            "row_counts": dict(self.row_counts),
            "error": self.error,
            "result_fingerprint": self.result_fingerprint,
            **({"product_sha256": self.product_sha256} if self.product_sha256 is not None else {}),
            **({"calculation": dict(self.calculation)} if self.calculation is not None else {}),
            PERSISTED_STEP_OUTPUT: (
                dict(self.produced_dataset) if self.produced_dataset is not None else None
            ),
            PERSISTED_MODEL_BRANCHES: (
                [dict(item) for item in self.model_branches]
                if self.model_branches is not None
                else None
            ),
        }

    def __post_init__(self):
        digest = self.product_sha256
        if digest is not None and (not isinstance(digest, str) or len(digest) != 64
                                   or any(c not in "0123456789abcdef" for c in digest)):
            raise WorkflowExecutionError("workflow step product must carry a SHA-256 digest")

    @staticmethod
    def _outputs(step_id, fields, *, publishing):
        """Validate the storage shape here. Consumers validate the declared contents."""
        produced = fields.get(PERSISTED_STEP_OUTPUT)
        if produced is not None or (publishing and PERSISTED_STEP_OUTPUT in fields):
            if not isinstance(produced, Mapping):
                raise WorkflowExecutionError(
                    f"workflow step {step_id!r} carries a {PERSISTED_STEP_OUTPUT} that must be an "
                    f"object, got {type(produced).__name__}"
                )
            produced = dict(produced)
        key = MODEL_BRANCHES_PAYLOAD_KEY if publishing else PERSISTED_MODEL_BRANCHES
        branches = fields.get(key)
        if branches is not None or (publishing and key in fields):
            if not isinstance(branches, list) or not all(isinstance(item, Mapping) for item in branches):
                raise WorkflowExecutionError(
                    f"workflow step {step_id!r} carries {PERSISTED_MODEL_BRANCHES} that must be a list of objects"
                )
            branches = [dict(item) for item in branches]
            if publishing:
                branches = json.loads(json.dumps(branches, ensure_ascii=False, sort_keys=True, allow_nan=False))
        return produced, branches

    @classmethod
    def completed(cls, step: WorkflowStep, result: WorkflowStepResult):
        if not isinstance(result, WorkflowStepResult):
            raise WorkflowExecutionError(f"workflow step {step.step_id} returned an invalid result")
        if result.empty_group_values:
            raise WorkflowExecutionError(
                f"workflow step {step.step_id} produced empty group values: "
                + ", ".join(str(value) for value in result.empty_group_values)
            )
        produced, branches = cls._outputs(step.step_id, result.payload, publishing=True)
        return cls(
            step_id=step.step_id, fingerprint=step.fingerprint, status="completed",
            artifact_ids=tuple(result.artifact_ids), row_counts=dict(result.row_counts),
            result_fingerprint=result.result_fingerprint or step.fingerprint,
            produced_dataset=produced, model_branches=branches, product_sha256=result.product_sha256,
            calculation=result.calculation,
        )

    def restore(self) -> WorkflowStepResult:
        payload: dict[str, Any] = {}
        if self.produced_dataset is not None:
            payload[PERSISTED_STEP_OUTPUT] = dict(self.produced_dataset)
        if self.model_branches is not None:
            payload[MODEL_BRANCHES_PAYLOAD_KEY] = [dict(item) for item in self.model_branches]
        return WorkflowStepResult(
            artifact_ids=list(self.artifact_ids), row_counts=dict(self.row_counts),
            result_fingerprint=self.result_fingerprint or self.fingerprint, payload=payload,
            restored_from_state=True, product_sha256=self.product_sha256, calculation=self.calculation,
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "WorkflowStepState":
        if "product_sha256" in value and value["product_sha256"] is None:
            raise WorkflowExecutionError("workflow step product must carry a SHA-256 digest")
        produced, branches = cls._outputs(value.get("step_id"), value, publishing=False)
        return cls(
            step_id=str(value["step_id"]),
            fingerprint=str(value["fingerprint"]),
            status=str(value.get("status", "pending")),
            artifact_ids=tuple(str(item) for item in value.get("artifact_ids", [])),
            row_counts={str(key): int(item) for key, item in (value.get("row_counts") or {}).items()},
            error=value.get("error"),
            result_fingerprint=value.get("result_fingerprint"),
            product_sha256=value.get("product_sha256"),
            calculation=dict(value["calculation"]) if isinstance(value.get("calculation"), Mapping) else None,
            produced_dataset=produced,
            model_branches=branches,
        )


@dataclass(frozen=True)
class WorkflowExecutionState:
    workflow_id: str
    plan_fingerprint: str
    status: str
    steps: dict[str, WorkflowStepState]

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_type": "workflow_state",
            "workflow_id": self.workflow_id,
            "plan_fingerprint": self.plan_fingerprint,
            "status": self.status,
            "steps": {key: value.to_dict() for key, value in self.steps.items()},
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "WorkflowExecutionState":
        return cls(
            workflow_id=str(value["workflow_id"]),
            plan_fingerprint=str(value["plan_fingerprint"]),
            status=str(value.get("status", "planned")),
            steps={
                str(key): WorkflowStepState.from_dict(item)
                for key, item in (value.get("steps") or {}).items()
            },
        )


_EXECUTING = ContextVar("executing_workflows", default=None)


class WorkflowStateStore:
    """Append-only workflow execution state used for resumable runs."""

    def __init__(self, project_root: Path | str, workflow_id: str, *, create: bool = True) -> None:
        if not workflow_id or Path(workflow_id).name != workflow_id:
            raise ValueError("workflow_id must be path-safe")
        self.workflow_id = workflow_id
        self.path = Path(project_root) / "workbench" / "workflows" / f"{workflow_id}.jsonl"
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def executing(self):
        return self.path.resolve() in (_EXECUTING.get() or {})

    def first_execution(self):
        return (_EXECUTING.get() or {}).get(self.path.resolve(), False)

    @contextmanager
    def execution(self):
        key = self.path.resolve()
        active = _EXECUTING.get() or {}
        if key in active:
            raise WorkflowExecutionError("a workflow cannot recursively execute itself")
        with exclusive_jsonl_lock(self.path.with_suffix(".execution")):
            first = not self.path.exists() and not self.path.with_suffix(".plan.json").exists()
            token = _EXECUTING.set({**active, key: first})
            try:
                yield
            finally:
                _EXECUTING.reset(token)

    def append(self, state: WorkflowExecutionState) -> None:
        if state.workflow_id != self.workflow_id:
            raise WorkflowExecutionError("the checkpoint belongs to another workflow")
        append_jsonl_atomic(self.path, state.to_dict())

    def current(self, draft: WorkflowDraft | None = None, *, plan_fingerprint=None) -> WorkflowExecutionState | None:
        try:
            saved, _ = journal_latest(self.path, "workflow_state")
            if saved is None:
                return None
            state = WorkflowExecutionState.from_dict(saved)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise WorkflowExecutionError("repair the invalid workflow checkpoint before resuming") from error
        if state.workflow_id != self.workflow_id or draft is not None and draft.workflow_id != self.workflow_id:
            raise WorkflowExecutionError("the checkpoint belongs to another workflow")
        expected = draft.plan_fingerprint if draft is not None else plan_fingerprint
        if expected is not None and state.plan_fingerprint != expected:
            raise WorkflowExecutionError("source fingerprint changed; workflow plan cannot resume")
        if any(key != step.step_id or state.status == "completed" and step.status != "completed"
               for key, step in state.steps.items()):
            raise WorkflowExecutionError("workflow checkpoint contains an inconsistent step")
        if draft is not None and ({step.step_id: step.fingerprint for step in draft.steps} !=
                                  {key: step.fingerprint for key, step in state.steps.items()}):
            raise WorkflowExecutionError("source fingerprint changed; workflow steps cannot resume")
        if draft is not None and any(
            state.steps[step.step_id].status == "completed" and any(
                parent not in state.steps or state.steps[parent].status != "completed" for parent in step.depends_on
            ) for step in draft.steps
        ):
            raise WorkflowExecutionError("a completed step depends on an unfinished step")
        return state


def freeze_workflow(root, draft, *, resumed):
    from ..artifacts import read_json, write_json
    from .research_history import source_receipt

    path = Path(root) / 'workbench/workflows' / f'{draft.workflow_id}.plan.json'
    if path.exists():
        if read_json(path)['draft'] != draft.to_dict():
            raise WorkflowExecutionError('frozen workflow specification set changed')
    elif not resumed:
        write_json(path, {'draft': draft.to_dict(), 'source': source_receipt(root, draft.target)})
