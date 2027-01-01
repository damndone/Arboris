"""Bound operation effects, session validation and workflow step receipts for all adapters."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

from ..repository.chains import RerunExecutor
from .operation_execution import ChainExecutionLease, OperationEffect, execution_key
from ..repository.operation_records import OperationRecord
from ..repository.proposals import ProposalConfirmation, ProposalStaleError
from .workflow import compile_workflow, execute_workflow
from .workflow_state import WorkflowDraft, WorkflowExecutionState, WorkflowStateStore
from ..operation_approvals import is_uploaded_fit
from ..research_contracts import same_request, uses_saved_kernels
from .research_history import completed_products, verify_workflow_reuse


def _receipt_plan(record):
    from ..contracts.common.errors import OperationValidationError

    try:
        return compile_workflow(workflow_id=record.execution["workflow_id"], target=record.target,
                                preconditions=record.preconditions, steps=record.changes["steps"])
    except OperationValidationError as exc:
        raise ValueError("The approved workflow no longer compiles.") from exc


def missing_workflow_step(project, record, workflow, *, draft=None):
    from ..repository.operation_records import OperationRecordStore

    store = OperationRecordStore(project / "workbench", create=False)
    parent = ProposalConfirmation.from_dict(record.confirmation)
    draft = draft or _receipt_plan(record)
    workflow_id = draft.workflow_id
    if (workflow["workflow_id"] != workflow_id or workflow["plan_fingerprint"] != record.execution["workflow_plan_fingerprint"]
            or draft.plan_fingerprint != workflow["plan_fingerprint"] or not 1 <= len(draft.steps) <= 8
            or workflow["steps"].keys() != {step.step_id for step in draft.steps}):
        return "workflow"
    for step in draft.steps:
        name = step.step_id
        state = workflow["steps"][name]
        pin = replace(parent, proposal_id=f"{workflow_id}_{name}", operation_id=step.operation_id,
                      revision=1, fingerprint=state["fingerprint"], preconditions={})
        try:
            child = store.for_confirmation(pin)
            if (child is None or child.actor_type != "workflow" or state["status"] != "completed"
                    or not child.matches_confirmation(ProposalConfirmation.from_dict(child.confirmation))):
                return name
        except (KeyError, OSError, ValueError):
            return name
        compiled = child.changes.get("compiled_spec", {})
        if (child.workflow_step_id != name or child.workflow_id != workflow_id or child.operation_id != step.operation_id
                or child.workflow_plan_fingerprint != workflow["plan_fingerprint"] or child.proposal_fingerprint != state["fingerprint"]
                or child.command_id != record.command_id or child.agent_session_id != record.agent_session_id
                or child.chain_id != record.chain_id or child.workflow_confirmation_id != "confirmation_" + record.record_id
                or child.target != {**record.target, "workflow_step_id": name}
                or child.status != "completed" or child.error or child.verification.get("passed") is not True
                or child.outputs.get("workflow_step_status") != "completed" or child.outputs.get("artifact_ids") != state["artifact_ids"]
                or not same_request(child.outputs.get("row_counts"), state["row_counts"])
                or step.fingerprint != state["fingerprint"] or not same_request(compiled, step.spec)
                or compiled.get("source_artifact_fingerprint") != record.preconditions["source_artifact_fingerprint"]):
            return name
    return None


def operation_execution_key(record):
    return execution_key(proposal_id=record.proposal_id, revision=record.proposal_revision,
                         fingerprint=record.proposal_fingerprint)


def require_workflow_effect(project, record, proposal, confirmation):
    """Bind completed receipts to the original approval before showing or reusing any result."""
    from ..operation_approvals import OperationApprovalStore

    record.require_verified_result(proposal)
    key = operation_execution_key(record)
    approval = OperationApprovalStore(project / "workbench").existing(confirmation)
    if (not approval or approval["status"] != "claimed" or not approval.get("started_at")
            or approval["execution_key"] != key or record.execution.get("execution_key") != key
            or approval["approval_id"] != record.execution.get("approval_id")
            or record.effect_status != "committed" or record.projection_status != "complete"):
        raise ValueError("The fit approval or execution binding changed.")
    if is_uploaded_fit(record):
        return None
    workflow = record.outputs["workflow_state"]
    workflow_id = record.execution["workflow_id"]
    draft = _receipt_plan(record)
    state = WorkflowStateStore(project, workflow_id, create=False).current(draft)
    if (state is None or state.status != "completed" or record.execution["bindings"]["workflow_id"] != workflow_id
            or record.outputs.get("workflow_id") != workflow_id or record.outputs.get("status") != "completed"
            or record.outputs.get("workflow_plan_fingerprint") != state.plan_fingerprint
            or record.outputs.get("run_id") or record.outputs.get("target_run_id")
            or not same_request(state.to_dict(), workflow) or missing_workflow_step(project, record, workflow, draft=draft)):
        raise ValueError("The workflow checkpoint or step receipt changed.")
    return state, draft


def workflow_failure_message(state: WorkflowExecutionState) -> str:
    """Keep the failed step's server-owned error visible to the caller."""

    failures = [
        f"{step_id}: {step.error or 'no step error was recorded'}"
        for step_id, step in state.steps.items()
        if step.status in {"failed", "blocked"}
    ]
    if not failures:
        return "workflow did not complete"
    completed = [key for key, item in state.steps.items() if item.status == "completed"]
    prefix = f"completed steps: {', '.join(completed)}; " if completed else ""
    return "workflow did not complete; " + prefix + "failed steps: " + "; ".join(failures)


def compile_registered_workflow(project_root, *, workflow_id, target, preconditions, composed_steps):
    """Pin every external input and compile against the same live schema at review and dispatch."""
    from ..data_operations import DataColumnCastValidationError
    from .research_history import PlanBindingError, registered_workflow_source, verify_data_input_bindings

    if composed_steps is None:
        raise ValueError(
            "operation.multi_step confirmed changes are missing steps"
        )
    try:
        source = registered_workflow_source(Path(project_root), target)
        if source.artifact_id != target["artifact_id"]:
            raise PlanBindingError("The workflow input no longer belongs to the selected dataset.")
        verify_data_input_bindings(project_root, target, composed_steps, preconditions,
                                   replay_source=source)
    except PlanBindingError as exc:
        if isinstance(exc.__cause__, DataColumnCastValidationError):
            raise exc.__cause__
        raise ProposalStaleError(str(exc)) from exc
    except (KeyError, OSError, TypeError, ValueError) as exc:
        raise ProposalStaleError("the proposal's dataset inputs or types changed") from exc
    pinned_digest = preconditions.get("source_artifact_fingerprint")
    if pinned_digest is not None and pinned_digest != source.sha256:
        raise ProposalStaleError("the proposal's registered dataset digest changed")
    frame = source.read_frame(kernels_only=uses_saved_kernels(composed_steps, preconditions))
    pinned_types = preconditions.get("design_column_types")
    if pinned_types is not None:
        actual_types = {col: str(frame[col].dtype) for col in pinned_types if col in frame}
        if actual_types != pinned_types:
            raise ProposalStaleError("the proposal's design column types changed")
    return compile_workflow(
        workflow_id=str(workflow_id),
        target=target,
        preconditions={
            **preconditions,
            "source_artifact_fingerprint": source.sha256,
        },
        steps=composed_steps,
        available_columns=list(map(str, frame.columns)) if frame is not None else None,
    )


class WorkflowRecords:
    """Rebuild confirmed workflows on live sources and bind every child audit record."""

    def _compile_workflow_record(
        self,
        record: OperationRecord,
        *,
        project_root: Path | str,
    ) -> WorkflowDraft:
        """Rebind a confirmed workflow proposal to the live source schema."""

        workflow_id = (
            record.workflow_id
            or record.execution.get("workflow_id")
            or f"workflow_{record.record_id}"
        )
        workflow = compile_registered_workflow(project_root, workflow_id=workflow_id, target=record.target,
            preconditions=record.preconditions, composed_steps=(record.changes or {}).get("steps"))
        bindings = workflow.execution_binding()
        if any(key in record.execution and (type(record.execution[key]) is not type(value)
                                            or record.execution[key] != value) for key, value in bindings.items()):
            raise ProposalStaleError("The prepared workflow plan changed. Review the current steps and source.")
        return replace(workflow, bindings=dict(record.execution.get("workflow_bindings", {})))

    def _persist_workflow_step_audit(
        self,
        parent: OperationRecord,
        draft: WorkflowDraft,
        state: WorkflowExecutionState,
    ) -> None:
        """Persist one auditable child record per compiled workflow step."""

        from ..contracts.workflow.proposal import workflow_authorization

        confirmation_id = f"confirmation_{parent.record_id}"
        for step in draft.steps:
            step_state = state.steps[step.step_id]
            authorization = workflow_authorization(
                workflow_id=draft.workflow_id,
                confirmation_id=confirmation_id,
                step_id=step.step_id,
                plan_fingerprint=draft.plan_fingerprint,
            )
            confirmation = ProposalConfirmation(
                proposal_id=f"{draft.workflow_id}_{step.step_id}",
                operation_id=step.operation_id,
                operation_version=step.operation_version,
                revision=1,
                fingerprint=step.fingerprint,
                session_id=parent.agent_session_id,
                chain_id=parent.chain_id,
                command_id=parent.command_id,
                target={**draft.target, "workflow_step_id": step.step_id},
                preconditions={
                    "source_fingerprint": parent.preconditions.get("context_fingerprint", ""),
                    "dependency_fingerprints": [
                        draft_step.fingerprint
                        for draft_step in draft.steps
                        if draft_step.step_id in step.depends_on
                    ],
                },
                actor_type="workflow",
                confirmed_at=parent.confirmation.get("confirmed_at", ""),
                status="confirmed",
                changes={"compiled_spec": step.spec},
            )
            child = self.operation_store.create_pending(
                confirmation,
                command_id=parent.command_id,
                workflow_authorization=authorization,
            )
            if child.status in {"completed", "failed", "stale", "cancelled"}:
                continue
            status = step_state.status
            terminal_status = status if status in {'completed', 'cancelled'} else 'failed'
            not_executed = status == 'cancelled' and step_state.error == 'workflow_cancelled_before_execution'
            self.operation_store.append_status(
                child.record_id,
                terminal_status,
                execution={
                    **child.execution,
                    **authorization,
                    "workflow_step_status": status,
                },
                outputs={
                    "workflow_step_id": step.step_id,
                    "workflow_step_status": status,
                    "artifact_ids": list(step_state.artifact_ids),
                    "row_counts": dict(step_state.row_counts),
                    **({'execution_status': 'not_executed'} if not_executed else {}),
                },
                verification={
                    "passed": status == "completed",
                    "status": status,
                    "workflow_confirmation": confirmation_id,
                },
                error=(
                    {"type": 'WorkflowStepCancelled' if status == 'cancelled' else 'WorkflowStepFailed',
                     "message": step_state.error or 'not run: another step in this workflow failed'}
                    if status != "completed"
                    else None
                ),
            )


class ConfirmedOperationHandler:
    """Apply the same proposal, source, session and chain boundaries before a side effect."""

    def __init__(
        self,
        orchestrator,
        *,
        executor_key: str,
        project_root: Path | str,
        current_context_fingerprint: str | None,
        current_active_head_run_id: str | None,
        rerun_executor: RerunExecutor | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.executor_key = executor_key
        self.project_root = project_root
        self.current_context_fingerprint = current_context_fingerprint
        self.current_active_head_run_id = current_active_head_run_id
        self.rerun_executor = rerun_executor

    def validate_session(self, record):
        from ..repository.sessions import require_active_session
        require_active_session(self.orchestrator.repository, record.agent_session_id)
        if not record.execution.get("bindings") and record.effect_status != "committed":
            proposal = self.orchestrator.proposal_store.latest_revision(record.proposal_id)
            if proposal.fingerprint != record.proposal_fingerprint or not proposal.has_valid_fingerprint():
                raise ProposalStaleError("The approved proposal changed before dispatch.")
            self.orchestrator.check_permission(proposal)

    def admit_research(self, record, *, first_dispatch):
        from ..research_specifications import freeze_operation
        return freeze_operation(self.project_root, record,
            self.orchestrator.plan_store.current(record.agent_session_id), first_dispatch=first_dispatch)

    async def validate(self, record: OperationRecord) -> None:
        self.validate_confirmation(record)

    def validate_confirmation(self, record):
        confirmation = self.orchestrator.proposal_store.validate_confirmation_preconditions(
            record.proposal_id,
            current_context_fingerprint=self.current_context_fingerprint,
            current_active_head_run_id=self.current_active_head_run_id,
        )
        if not record.matches_confirmation(confirmation):
            raise ProposalStaleError("The operation does not match its confirmed request.")

    def acquire_domain_lease(
        self,
        record: OperationRecord,
        *,
        execution_key: str,
    ) -> ChainExecutionLease:
        lease = ChainExecutionLease(
            self.orchestrator.repository.root,
            chain_id=(f"upload:{record.preconditions['genesis_draft']['draft_id']}" if is_uploaded_fit(record) else record.chain_id),
            active_head_run_id=("" if is_uploaded_fit(record) else str(record.preconditions["active_head_run_id"])),
            execution_key=execution_key,
        )
        lease.acquire()
        return lease

    def release_domain_lease(
        self,
        record: OperationRecord,
        *,
        execution_key: str,
        lease: ChainExecutionLease,
    ) -> None:
        lease.release()

    async def commit_domain_state(
        self,
        record: OperationRecord,
        *,
        execution_key: str,
        effect: OperationEffect,
    ) -> OperationEffect:
        return await self.orchestrator._commit_domain_state(
            record,
            effect=effect,
        )

    def publish_state(self, record: OperationRecord, *, phase: str) -> None:
        self.orchestrator.publish_operation_state(record, phase=phase)


class WorkflowOperationHandler(ConfirmedOperationHandler):
    def __init__(self, *args, executor=execute_workflow, upload=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.execute_workflow = executor
        self.upload = upload

    async def validate(self, record):
        await super().validate(record)
        if self.upload is None or record.execution.get("bindings"):
            self.orchestrator._compile_workflow_record(record, project_root=self.project_root)
            return
        binding = self.upload.workflow_source
        if (binding is None or binding.source_sha256 != record.preconditions.get("source_artifact_fingerprint")
                or record.target != {"run_id": binding.run_id, "node_ref": binding.node_ref, "artifact_id": binding.artifact_id}):
            raise ProposalStaleError("The uploaded dataset no longer matches the reviewed source.")

    def _materialize_upload(self, record, execution_key):
        from ..repository.notebooks import NotebookRepository
        from ..operation_approvals import OperationApprovalStore
        from .notebook_source_materialization import materialize_notebook_upload_source

        approvals = OperationApprovalStore(self.orchestrator.repository.root)
        approvals.start(record.execution["approval_id"], execution_key=execution_key)
        notebook = NotebookRepository(self.project_root).project_dataset(self.upload, created_by=record.actor_type)
        materialize_notebook_upload_source(self.project_root, source=self.upload, run_family_id=notebook.run_family_id)

    async def prepare(self, record, *, execution_key, failpoint):
        if self.upload is not None and not record.execution.get("bindings"):
            self._materialize_upload(record, execution_key)
        draft = self.orchestrator._compile_workflow_record(record, project_root=self.project_root)
        return OperationEffect(execution={**record.execution, **draft.execution_binding()}, status="submitted")

    async def _run_workflow(self, record, draft):
        try:
            return await asyncio.to_thread(self.execute_workflow, self.project_root, draft)
        except asyncio.CancelledError:
            state = WorkflowStateStore(self.project_root, draft.workflow_id).current(draft)
            if state is not None:
                self.orchestrator._persist_workflow_step_audit(record, draft, state)
            raise

    async def execute(self, record, *, execution_key, failpoint):
        draft = self.orchestrator._compile_workflow_record(record, project_root=self.project_root)
        bound = record.execution.get("bindings")
        if bound:
            if bound.get("workflow_id") != draft.workflow_id:
                raise ValueError("The bound effect belongs to another workflow.")
            state = WorkflowStateStore(self.project_root, draft.workflow_id, create=False).current(draft)
            if state is None or state.status != "completed":
                raise ValueError("The bound workflow has no completed checkpoint. Inspect its recorded effects.")
            products = verify_workflow_reuse(self.project_root, draft, state)
        else:
            state = await self._run_workflow(record, draft)
            self.orchestrator._persist_workflow_step_audit(record, draft, state)
            if state.status != "completed":
                raise ValueError(workflow_failure_message(state))
            products = completed_products(self.project_root, draft, state)
        return OperationEffect(
            outputs={"status": "completed", "workflow_id": draft.workflow_id,
                     "workflow_plan_fingerprint": draft.plan_fingerprint, "workflow_state": state.to_dict(),
                     "post_estimation_results": products},
            execution={**record.execution, **draft.execution_binding()}, bindings={"workflow_id": draft.workflow_id},
            verification={"passed": True, "status": "completed",
                          "checks": {"completed_steps": len(state.steps), "code_execute_used": any(
                              s.operation_id == "code.execute" for s in draft.steps)}})

    reconcile = execute
