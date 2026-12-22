"""Verify the selected dataset, dispatch the approved workflow and reconcile its recorded outputs."""
from __future__ import annotations

from typing import Any, Mapping, Sequence, Iterable
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path

from ..data_operations.source_cache import workflow_source_scope
from ..repository.proposals import ProposalStaleError
from ..services.research_history import bind_data_inputs
from ..operation_approvals import OperationApprovalError, project_permission_rules
from ..research_actions import workflow_allowed
from ..research_contracts import workflow_compilation
from .context import NotebookPlanningContextV1
from .execution_results import (
    artifact_validation_scope as validation_scope,
    contract_artifact_projection,
    workflow_execution_receipt,
    workflow_produced_artifacts, trace_execution_result,
    ExecutionOutcome,
)
from .errors import (
    OptionRevisionStale,
    OptionValidationFailed,
    OptionExecutionReceiptRequired,
    OptionLifecycleTransitionInvalid,
    OptionMaterializationRequired,
)
from .store import RECORD_EXECUTION, RECORD_EXECUTION_RESULT
from ..lineage.workflow_source import workflow_source_pin
from ..services.server_run_artifacts import ServerOwnedArtifactManifestError, read_terminal_run_artifacts
from ..contracts.agent.notebook_option import NotebookOptionRevisionV12
from ..canonical import sha256_canonical
from ..lineage.run_family import assert_run_in_family
from ..services.notebook_source_materialization import materialize_notebook_upload_source
from .trace import TraceWriter
from ..services.workflow_operations import compile_registered_workflow
from .artifacts import COMMITTABLE_VALIDATION_STATUSES, validate_produced_artifacts
from .lifecycle import assert_executable, execution_for, trace_execution_start, require_confirmable
from .proposal import OptionRevisionPins
from .workflow_artifacts import (
    p7_capability_ids_from_steps,
    persist_workflow_result_manifest,
    workflow_result_artifact_id,
)
from .operations import execute_workflow_option, notebook_operations


class ServiceWorkflow:
    @workflow_compilation()
    @workflow_source_scope()
    def confirm_and_execute_workflow(
        self,
        notebook_id: str,
        option_id: str,
        *,
        option_revision: int,
        proposal_id: str,
        proposal_revision: int,
        context: NotebookPlanningContextV1,
        trace: TraceWriter | None = None,
        operation_record=None,
    ) -> dict[str, Any]:
        """Bind one reviewed revision, dispatch once, then publish only the verified server result."""
        pins = OptionRevisionPins(option_revision, proposal_id, proposal_revision)
        view, notebook, version = self._checked_workflow(notebook_id, option_id, pins, context, operation_record)
        operations = notebook_operations(self)
        workflow, execution, prepared = self._start_workflow(notebook, version, view, operations, operation_record, trace)
        return self._dispatch_workflow(notebook, view, operations, workflow, prepared, execution, pins, trace)

    def _checked_workflow(self, notebook_id, option_id, pins, context, operation_record):
        view = self.store.read_option(notebook_id, option_id)
        current = view.current_revision
        proposal = view.current_stored_revision.proposal
        pins.require_current(
            current, message="workflow confirmation does not match the current option revision"
        )
        if operation_record is not None and not proposal.matches_operation(
                operation_record, project_root=self.project_root):
            raise OptionRevisionStale.for_revision(
                current, "the workflow differs from the approved operation", reason="workflow_approval_mismatch")
        if proposal.operation_id != "operation.multi_step":
            raise OptionValidationFailed(
                "the selected option is not a composed workflow",
                option_id=option_id,
                option_revision=current.option_revision,
            )
        version = self.store.notebook_version(notebook_id)
        notebook = self.validate_confirmation_context(view, context)
        require_confirmable(view)
        return view, notebook, version

    def validate_confirmation_context(self, view, context):
        """Recheck stored sources and executable bindings for a card or manual confirmation."""
        current, proposal = view.current_revision, view.current_stored_revision.proposal
        notebook_id = view.notebook_id
        sources = self._verify_option_sources(notebook_id, view.current_stored_revision)
        if sources.binding is not None:
            from .lifecycle import bound_operation, require_execution_mode

            bound_operation(current, proposal, sources.binding)
            require_execution_mode(current, proposal)
        notebook = sources.notebook
        assert_executable(current, context)
        if proposal.operation_id != "operation.multi_step":
            return notebook
        if (context.notebook_id != notebook_id or context.user_focus != notebook.user_focus
                or context.active_head_run_id != notebook.active_head_run_id
                or context.run_family_id != notebook.run_family_id):
            raise OptionRevisionStale.for_revision(current,
                "Review the current notebook before confirming.", reason="notebook_scope_changed")
        expected = workflow_source_pin(context)
        if expected is None:
            raise OptionValidationFailed(
                "the Notebook has no server-resolved raw source for a composed workflow", notebook_id=notebook_id)
        if proposal.target != expected["target"] or proposal.preconditions != expected["preconditions"]:
            raise OptionRevisionStale(
                "workflow source pin no longer matches the current Notebook source",
                option_id=view.option_id, requested_revision=current.option_revision, current_revision=current.option_revision,
                reason="workflow_source_changed")
        return notebook

    def _start_workflow(self, notebook, version, view, operations, operation_record, trace):
        current, proposal = view.current_revision, view.current_stored_revision.proposal
        notebook_id, option_id = notebook.notebook_id, current.option_id

        def check_policy():
            if not workflow_allowed((step["operation_id"] for step in proposal.changes["steps"]),
                                    (project_permission_rules(self.project_root),)):
                raise PermissionError("Project policy denies this workflow.")

        check_policy()

        @contextmanager
        def permit(**bindings):
            if operation_record is None:
                check_policy()
            approval = (operations.preparation_permit(operation_record, **bindings)
                        if operation_record is not None else nullcontext())
            with approval as prepared, self.store.workflow_permit(view, notebook, version, reserve=not bindings):
                yield prepared

        source = notebook.projection_source
        if (source and source.kind == "dataset" and source.workflow_source
                and source.workflow_source.source_kind == "dataset_upload"):
            materialize_notebook_upload_source(self.project_root, source=source,
                run_family_id=notebook.run_family_id, reservation_permit=permit)
        identity = dict(notebook_id=notebook_id, option_id=option_id, option_revision=current.option_revision)
        digest = sha256_canonical({**identity, "proposal_hash": proposal.canonical_hash(), "target": proposal.target})
        workflow = self._review_workflow(notebook, proposal, "workflow_" + digest[:24], operation_record)
        provenance = {**identity, "run_family_id": notebook.run_family_id, "option_revision": str(current.option_revision)}
        workflow = replace(workflow, bindings={"notebook_provenance": provenance})
        execution = execution_for(current)
        with permit(**workflow.execution_binding(), workflow_bindings=workflow.bindings) as prepared:
            self._begin_execution(notebook_id, view, trace=trace, workflow=True, receipt={
                "record_type": RECORD_EXECUTION, "option_id": option_id, "option_revision": current.option_revision,
                "execution": execution.to_dict(), "workflow_id": workflow.workflow_id,
                "workflow_plan_fingerprint": workflow.plan_fingerprint,
            })
        trace_execution_start(trace, current, workflow=True)
        return workflow, execution, prepared

    def _workflow_artifacts(self, notebook_id, current, proposal, workflow, state):
        contract = current.artifact_contract
        produced = workflow_produced_artifacts(self.project_root, workflow, state, contract)
        if state.status == "completed" and p7_capability_ids_from_steps(workflow.steps):
            artifact_id = workflow_result_artifact_id(notebook_id=notebook_id, option_id=current.option_id,
                                                      proposal_hash=proposal.canonical_hash())
            produced.append(persist_workflow_result_manifest(
                self.project_root, artifact_id=artifact_id, workflow=workflow, state=state, produced_artifacts=produced))
        return produced

    def _dispatch_workflow(self, notebook, view, operations, workflow, prepared, execution, pins, trace):
        current, proposal = view.current_revision, view.current_stored_revision.proposal
        notebook_id, option_id = notebook.notebook_id, current.option_id
        operation = receipt = None
        try:
            executed = execute_workflow_option(operations, notebook=notebook, option_id=option_id,
                revision=current, proposal=proposal, workflow=workflow, operation_record=prepared)
            operation, state = executed.operation, executed.state
            receipt = workflow_execution_receipt(self.project_root, workflow, state)
            produced = self._workflow_artifacts(notebook_id, current, proposal, workflow, state)
        except Exception as error:
            outcome = self.complete_execution(
                notebook_id, option_id, execution_status="failed", produced_artifacts=(),
                error_code="WORKFLOW_EXECUTION_FAILED", trace=trace, server_workflow_execution=True, pins=pins)
            if isinstance(error, (PermissionError, OperationApprovalError)) or (
                    prepared is not None and isinstance(error, ProposalStaleError)):
                raise
        else:
            success = state.status == "completed"
            outcome = self.complete_execution(
                notebook_id, option_id, execution_status="succeeded" if success else "failed",
                error_code=None if success else "WORKFLOW_EXECUTION_FAILED", trace=trace, pins=pins,
                server_workflow_execution=True, workflow_execution=receipt, ambient_artifacts=produced,
                artifact_validation_scope_mode="server_owned_workflow_projection")
        result = {"execution": execution.to_dict(), "outcome": outcome.to_dict()}
        if receipt is not None:
            result["workflow_execution"] = receipt
        if operation is not None:
            result["operation"] = operation.to_dict()
        return result

    def complete_execution(
        self,
        notebook_id: str,
        option_id: str,
        *,
        execution_status: str,
        run_id: str | None = None,
        produced_artifacts: Iterable[Mapping[str, Any]] | None = None,
        error_code: str | None = None,
        trace: TraceWriter | None = None,
        server_workflow_execution: bool = False,
        workflow_execution: Mapping[str, Any] | None = None,
        artifact_validation_scope_mode: str | None = None,
        ambient_artifacts: Sequence[Mapping[str, Any]] | None = None,
        pins: OptionRevisionPins | None = None,
    ) -> ExecutionOutcome:
        """Commit only the reviewed revision after execution and artifact validation both succeed."""
        view = self._completion_view(notebook_id, option_id, pins, server_workflow_execution, trace)
        current = view.current_revision
        ambient = (self._read_run_artifacts(run_id) if ambient_artifacts is None
                   else [dict(record) for record in ambient_artifacts])
        if produced_artifacts is None:
            artifacts = contract_artifact_projection(current.artifact_contract, ambient)
            mode = "contract_projection"
        else:
            artifacts = [dict(record) for record in produced_artifacts]
            mode = "server_owned_artifact_manifest" if server_workflow_execution else "explicit_produced_artifacts"
        scope = validation_scope(artifact_validation_scope_mode or mode, ambient)
        validation = validate_produced_artifacts(current.artifact_contract, artifacts)
        checked = validation["validation_status"]
        commit = execution_status == "succeeded" and checked in COMMITTABLE_VALIDATION_STATUSES
        result = {
            "record_type": RECORD_EXECUTION_RESULT, "option_id": option_id,
            "option_revision": current.option_revision, "run_id": run_id, "execution_status": execution_status,
            "artifact_validation": validation, "artifact_validation_scope": scope, "committed": commit,
        }
        if server_workflow_execution and workflow_execution is not None:
            result["workflow_execution"] = dict(workflow_execution)
        trace_execution_result(trace, result, error_code)
        status = self._finish_execution(
            notebook_id, view, result, reason="artifact_contract_" + checked, retry="artifact_contract_retry",
            trace=trace, workflow=server_workflow_execution and current.materializable)
        if commit and run_id:
            self.set_active_head(notebook_id, run_id, reason="option_executed", trace=trace)
        elif run_id:
            self.store.append_notebook_state(notebook_id, {
                "last_attempt_run_id": run_id, "reason": "execution_not_committable"})
        return ExecutionOutcome(
            option_id=option_id, option_revision=current.option_revision, run_id=run_id,
            execution_status=execution_status, artifact_validation=validation, artifact_validation_scope=scope,
            active_head_advanced=bool(commit and run_id), lifecycle_status=status)

    def _completion_view(self, notebook_id, option_id, pins, server_workflow, trace):
        view = self.store.read_option(notebook_id, option_id)
        current = view.current_revision
        if pins is not None:
            pins.require_current(current, message="The workflow result belongs to an earlier revision.")
        self._verify_option_sources(notebook_id, view.current_stored_revision)
        if isinstance(current, NotebookOptionRevisionV12) and current.capability_resolution_binding_ref is not None:
            raise OptionExecutionReceiptRequired(
                "a bound capability execution must be completed from a server-owned CF4 receipt",
                option_id=option_id, option_revision=current.option_revision, reason="capability_execution_receipt_required")
        if not current.materializable or server_workflow:
            return view
        if self.store.read_materialization(notebook_id, option_id, current.option_revision) is None:
            raise OptionMaterializationRequired(
                f"option {option_id} revision {current.option_revision} requires "
                "a persisted OptionMaterialization record before completion",
                option_id=option_id, option_revision=current.option_revision, contract_version=current.contract_version)
        if view.lifecycle_status == "materialized":
            self._transition(notebook_id, view, to_status="executing", actor="system",
                             reason="draft_execution_started", trace=trace)
            trace_execution_start(trace, current)
            view = self.store.read_option(notebook_id, option_id)
            OptionRevisionPins.from_revision(current).require_current(
                view.current_revision, message="The draft changed before its result was recorded.")
        if view.lifecycle_status != "executing":
            raise OptionLifecycleTransitionInvalid(
                f"option {option_id} is {view.lifecycle_status}; only an executing materialized option can complete",
                option_id=option_id, lifecycle_status=view.lifecycle_status)
        return view

    def complete_execution_from_server_run(
        self,
        notebook_id: str,
        option_id: str,
        *,
        run_id: str,
        trace: TraceWriter | None = None,
    ) -> ExecutionOutcome:
        """Accept only terminal records read from a run in this notebook's family."""
        if not isinstance(run_id, str) or not run_id:
            raise OptionExecutionReceiptRequired(
                "server-owned completion requires a non-empty run_id"
            )
        if Path(run_id).name != run_id or run_id in {".", ".."}:
            raise OptionExecutionReceiptRequired(
                "server-owned completion run_id is not path-safe",
                run_id=run_id,
            )
        notebook = self.get_notebook(notebook_id)
        try:
            assert_run_in_family(
                self.project_root,
                run_family_id=notebook.run_family_id,
                run_id=run_id,
            )
        except (OSError, ValueError, KeyError) as exc:
            raise OptionExecutionReceiptRequired(
                "server-owned completion run is not bound to this notebook family",
                run_id=run_id,
            ) from exc
        try:
            terminal_status, records = read_terminal_run_artifacts(self.project_root, run_id)
        except ServerOwnedArtifactManifestError as error:
            raise OptionExecutionReceiptRequired(str(error), **error.details) from error
        return self.complete_execution(
            notebook_id,
            option_id,
            execution_status=("succeeded" if terminal_status == "completed" else "failed"),
            run_id=run_id,
            ambient_artifacts=records,
            error_code=(None if terminal_status == "completed" else "RUN_EXECUTION_FAILED"),
            trace=trace,
            server_workflow_execution=True,
            artifact_validation_scope_mode="server_owned_contract_projection",
        )

    def _review_workflow(self, notebook, proposal, workflow_id, operation_record):
        source = notebook.projection_source
        steps = proposal.changes["steps"]
        try:
            conditions = (operation_record.preconditions if operation_record is not None else
                          bind_data_inputs(self.project_root, proposal.target, steps, proposal.preconditions))
            if source is not None and source.kind == "dataset" and source.workflow_source is not None:
                digest = source.workflow_source.source_sha256
                if conditions.get("source_artifact_fingerprint", digest) != digest:
                    raise ProposalStaleError("The approved dataset digest changed.")
                conditions = {**conditions, "source_artifact_fingerprint": digest}
            return compile_registered_workflow(self.project_root, workflow_id=workflow_id, target=proposal.target,
                                               preconditions=conditions, composed_steps=steps)
        except (OSError, ValueError, KeyError, ProposalStaleError) as error:
            raise OptionRevisionStale(
                "The notebook workflow inputs changed or are unavailable. Review the source and steps.",
                notebook_id=notebook.notebook_id, reason="workflow_source_changed",
            ) from error
