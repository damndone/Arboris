"""Admit confirmed notebook options through the shared Workbench operation lifecycle."""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass

from ..jsonl_store import read_jsonl
from ..operation_approvals import OperationApprovalError
from ..repository.proposals import ProposalStaleError
from ..repository.session_events import AgentEventStream
from ..services.operation_execution import ChainExecutionLease, OperationEffect
from ..repository.operation_records import OperationRecord
from ..services import operation_requests
from ..services.operation_service import OperationService
from ..services.workflow_operations import ConfirmedOperationHandler, WorkflowOperationHandler
from ..repository.sessions import JsonlSessionRepository
from ..contracts.agent.notebook_option import NotebookOptionRevisionV12
from ..capability_factory.notebook_bridge import NotebookExecutionDispatch
from .context import NotebookPlanningContextV1
from .trace import TraceWriter
from .lifecycle import assert_executable, bound_operation, execution_for, require_execution_mode
from .errors import OptionExecutionGatewayUnavailable, OptionLifecycleTransitionInvalid, OptionRevisionStale
from .proposal import OptionRevisionPins
from .store import RECORD_EXECUTION, RECORD_EXECUTION_RESULT, OptionView, StoredRevision
from ..repository.chains import ensure_chain_root, session_owns_chain
from ..services.workflow import WorkflowDraft, WorkflowExecutionError, WorkflowExecutionState, WorkflowStateStore


def capability_handler(operations, *, notebook_service, **options):
    if notebook_service is None or notebook_service.project_root.resolve() != operations.repository.root.parent.resolve():
        raise OptionExecutionGatewayUnavailable("The configured capability execution service is required for recovery.")
    return CapabilityOperationHandler(operations, service=notebook_service, **options)


def _handler(operations, record, *, notebook_service, **options):
    if record.execution.get("capability_notebook_id"):
        return capability_handler(operations, notebook_service=notebook_service, **options)
    if (record.operation_id != "operation.multi_step" or options["executor_key"] != record.operation_id
            or not record.execution.get("workflow_bindings", {}).get("notebook_provenance")):
        raise WorkflowExecutionError("The approved operation does not belong to a notebook workflow.")
    return WorkflowOperationHandler(operations, **options)


def notebook_operations(service):
    repository = JsonlSessionRepository(service.project_root / "workbench")
    return OperationService(repository, AgentEventStream(repository.root), operation_registry=service.registry,
                            handler_factory=_handler)


def _admit(operations, notebook_id, request, proposal_id, *, source=None):
    repository = operations.repository
    session_id, chain_id = f"agent_notebook_{notebook_id}", f"notebook:{notebook_id}"
    try:
        if not session_owns_chain(repository, session_id=session_id, chain_id=chain_id):
            raise WorkflowExecutionError("The notebook session no longer owns this chain.")
    except KeyError:
        repository.create_session(session_id, chain_id=chain_id, role="chain")
    if source is not None:
        ensure_chain_root(repository.root, runs_root=repository.root.parent / "runs", chain_id=chain_id,
                          active_head_run_id=source, agent_session_id=session_id)
    return operation_requests.admit(request, repository=repository, operation_registry=operations.operation_registry,
        events=operations.events, proposal_store=operations.proposal_store, session_id=session_id, chain_id=chain_id,
        proposal_id=proposal_id, command_id=None).proposal


def _confirm(operations, proposal):
    return operations.confirm_proposal(proposal.proposal_id, revision=proposal.revision,
        fingerprint=proposal.fingerprint, actor_type="human_ui",
        current_context_fingerprint=proposal.preconditions.get("context_fingerprint"),
        current_active_head_run_id=proposal.preconditions.get("active_head_run_id"))


def _bind(operations, record, **bindings):
    if any(key in record.execution and record.execution[key] != value for key, value in bindings.items()):
        raise OptionRevisionStale("The approved operation already belongs to a different notebook option.")
    return operations.operation_store.bind_pending(record, **bindings)


def _dispatch(operations, record, *, service=None):
    try:
        return asyncio.run(operations.execute_confirmed_operation(record.record_id,
            project_root=operations.repository.root.parent, notebook_service=service,
            current_context_fingerprint=record.preconditions.get("context_fingerprint"),
            current_active_head_run_id=record.preconditions.get("active_head_run_id")))
    except (PermissionError, OperationApprovalError, ProposalStaleError) as error:
        operations.reject_preparation(record, error=error)
        raise


def capability_proposal_id(notebook_id, option_id, revision):
    pins = OptionRevisionPins.from_revision(revision)
    identity = hashlib.sha256(json.dumps([
        notebook_id, option_id, pins.option_revision, pins.proposal_id, pins.proposal_revision
    ]).encode()).hexdigest()
    return f"proposal_capability_{identity}"


def approved_option_revision(
    record: OperationRecord, view: OptionView, *, include_history: bool = False
) -> StoredRevision:
    revisions = view.stored_revisions if include_history else (view.current_stored_revision,)
    for stored in revisions:
        if (record.proposal_id == capability_proposal_id(view.notebook_id, view.option_id, stored.revision)
                and stored.proposal.matches_operation(record)):
            return stored
    raise OptionRevisionStale(
        "the capability option revision changed after operation approval",
        option_id=view.option_id,
        current_revision=view.current_revision.option_revision,
        reason="proposal_pin_mismatch",
    )


def _option_view(service, notebook_id, option_id, pins):
    view = service.store.read_option(notebook_id, option_id)
    if pins is not None:
        pins.require_current(
            view.current_revision, message="execution request does not match the current option revision"
        )
    return view


def prepare_operation(service, notebook_id, option_id, *, pins: OptionRevisionPins | None = None):

    view = _option_view(service, notebook_id, option_id, pins)
    typed, revision = view.current_stored_revision.proposal, view.current_revision
    binding = service._verify_option_sources(notebook_id, view.current_stored_revision).binding
    bound_operation(revision, typed, binding)
    require_execution_mode(revision, typed)
    operations = notebook_operations(service)
    proposal_id = capability_proposal_id(notebook_id, option_id, revision)
    try:
        proposal = operations.proposal_store.latest_revision(proposal_id)
    except KeyError:
        proposal = _admit(operations, notebook_id, typed.request_for_revision(revision), proposal_id)
    if not typed.matches_operation(proposal):
        raise OptionRevisionStale.for_revision(
            revision, "the pending operation no longer matches the selected option", reason="proposal_pin_mismatch")
    record = _confirm(operations, proposal)
    return operations, _bind(operations, record, capability_notebook_id=notebook_id,
        capability_option_id=option_id, capability_option_revision=revision.option_revision)


def confirm_and_execute(
    service, notebook_id, option_id, *,
    pins: OptionRevisionPins | None = None,
    operation_record: OperationRecord | None = None,
):
    if service.execution_gateway is None:
        if pins is not None:
            _option_view(service, notebook_id, option_id, pins)
        raise OptionExecutionGatewayUnavailable("explicit capability execution is unavailable on this host",
            option_id=option_id, reason="trusted_execution_gateway_unavailable")
    if operation_record is None:
        operations, record = prepare_operation(service, notebook_id, option_id, pins=pins)
    else:
        view = _option_view(service, notebook_id, option_id, pins)
        operations = notebook_operations(service)
        record = operations.operation_store.get(operation_record.record_id)
        approved = approved_option_revision(record, view, include_history=record.execution.get("capability_dispatch_started") is True)
        record = _bind(operations, record, capability_notebook_id=notebook_id, capability_option_id=option_id,
                       capability_option_revision=approved.revision.option_revision)
    record = _dispatch(operations, record, service=service)
    raw = record.outputs.get("capability_dispatch")
    if raw is None:
        raise OptionExecutionGatewayUnavailable("The capability operation has no original dispatch receipt.",
            option_id=option_id, reason="original_dispatch_receipt_required")
    return NotebookExecutionDispatch(**raw)


class CapabilityOperationHandler(ConfirmedOperationHandler):
    def __init__(self, *args, service, **kwargs):
        super().__init__(*args, **kwargs)
        self.service = service

    async def validate(self, record):
        self.validate_confirmation(record)
        notebook_id, option_id = record.execution["capability_notebook_id"], record.execution["capability_option_id"]
        view = self.service.store.read_option(notebook_id, option_id)
        approved_option_revision(
            record, view, include_history=record.execution.get("capability_dispatch_started") is True)

    def acquire_domain_lease(self, record, *, execution_key):
        lease = ChainExecutionLease(self.orchestrator.repository.root, chain_id=record.chain_id,
            active_head_run_id=str(record.preconditions.get("active_head_run_id") or record.execution["capability_notebook_id"]),
            execution_key=execution_key)
        lease.acquire()
        return lease

    async def prepare(self, record, *, execution_key, failpoint):
        execution = dict(record.execution)
        if execution.get("capability_dispatch_started"):
            execution["bindings"] = {"capability_option_id":execution["capability_option_id"]}
        return OperationEffect(execution=execution, status="submitted")

    async def execute(self, record, *, execution_key, failpoint):
        notebook_id, option_id = record.execution["capability_notebook_id"], record.execution["capability_option_id"]
        record = self.orchestrator.operation_store.append_status(record.record_id, record.status,
            execution={**record.execution, "capability_dispatch_started":True})
        dispatch = await asyncio.to_thread(self.service._dispatch_capability_option, notebook_id, option_id,
            context=self.service.compile_context(notebook_id), operation_record=record)
        return self._dispatch_effect(record, dispatch.to_dict())

    def restore_receipt_binding(self, record):
        raw = self._original_receipt(record)
        if raw is None:
            return record
        return self.orchestrator.operation_store.append_status(record.record_id, record.status,
            execution={**record.execution, "bindings":{"capability_option_id":record.execution["capability_option_id"]}},
            outputs={**record.outputs, "capability_dispatch":raw})

    def _original_receipt(self, record):
        notebook_id, option_id = record.execution["capability_notebook_id"], record.execution["capability_option_id"]
        rows = read_jsonl(self.service.store._option_path(notebook_id, option_id))
        for row in reversed(rows):
            if (row.get("record_type") == "capability_dispatch_receipt"
                    and row.get("operation_record_id") == record.record_id
                    and row.get("approval_id") == record.execution["approval_id"]):
                return row["dispatch"]
        return None

    async def reconcile(self, record, *, execution_key, failpoint):
        raw = self._original_receipt(record)
        if raw is not None:
            return self._dispatch_effect(record, raw)
        return OperationEffect(status="running", execution=record.execution,
            error={"code":"CF4_ORIGINAL_DISPATCH_RECEIPT_REQUIRED"})

    def _dispatch_effect(self, record, dispatch):
        status = dispatch["status"]
        terminal = status in {"completed", "failed", "unsupported"}
        return OperationEffect(outputs={"capability_dispatch":dispatch, **({"target_run_id":dispatch["run_id"]} if dispatch.get("run_id") else {})}, execution=record.execution,
            bindings={"capability_option_id":record.execution["capability_option_id"]},
            status=("failed" if status == "unsupported" else status) if terminal else "running", verification={"passed":status == "completed"},
            error={"code":"CF4_" + status.upper()} if status in {"failed", "unsupported", "dispatch_unknown"} else None)

    async def commit_domain_state(self, record, *, execution_key, effect):
        return effect


@dataclass(frozen=True)
class NotebookWorkflowOperation:
    operation: OperationRecord
    state: WorkflowExecutionState


def execute_workflow_option(operations, *, notebook, option_id, revision, proposal, workflow: WorkflowDraft, operation_record=None):
    """Notebook owns source/option approval; the common lifecycle owns effects."""

    root = operations.repository.root.parent
    if operation_record is None:
        request = proposal.to_operation_request(
            preconditions=workflow.preconditions,
            evidence_refs=(f"notebook:{notebook.notebook_id}:{option_id}:v{revision.option_revision}",),
            expected_effect=("Execute the explicitly confirmed Notebook workflow.",), risks=())
        admitted = _admit(operations, notebook.notebook_id, request, f"proposal_notebook_{workflow.workflow_id}",
                          source=str(proposal.target["run_id"]))
        record = _confirm(operations, admitted)
        record = _bind(operations, record, **workflow.execution_binding(), workflow_bindings=workflow.bindings)
    else:
        record = operations.operation_store.get(operation_record.record_id)
        if record != operation_record or not session_owns_chain(
                operations.repository, session_id=record.agent_session_id, chain_id=record.chain_id):
            raise OptionRevisionStale("The approved notebook workflow changed before execution.")
    record = _dispatch(operations, record)
    state = WorkflowStateStore(root, workflow.workflow_id).current(workflow)
    from ..research_contracts import same_request

    if state is None or state.status == "completed" and (
            record.status != "completed" or not same_request(record.outputs.get("workflow_state"), state.to_dict())):
        raise WorkflowExecutionError("The workflow checkpoint does not match the confirmed operation.")
    return NotebookWorkflowOperation(record, state)


class ServiceExecution:
    def confirm_and_execute(
        self,
        notebook_id: str,
        option_id: str,
        *,
        context: NotebookPlanningContextV1,
        trace: TraceWriter | None = None,
        pins: OptionRevisionPins | None = None,
        operation_record: OperationRecord | None = None,
    ) -> NotebookExecutionDispatch:
        return confirm_and_execute(
            self, notebook_id, option_id, pins=pins, operation_record=operation_record
        )

    def _dispatch_capability_option(
        self,
        notebook_id: str,
        option_id: str,
        *,
        context: NotebookPlanningContextV1,
        operation_record: OperationRecord,
        trace: TraceWriter | None = None,
    ) -> NotebookExecutionDispatch:
        if self.execution_gateway is None:
            raise OptionExecutionGatewayUnavailable(
                "explicit capability execution is unavailable on this host",
                option_id=option_id,
                reason="trusted_execution_gateway_unavailable",
            )

        view = self.store.read_option(notebook_id, option_id)
        approved = approved_option_revision(operation_record, view)
        current = approved.revision
        if not isinstance(current, NotebookOptionRevisionV12):
            raise OptionRevisionStale.for_revision(
                current, "confirm_and_execute requires NotebookOptionRevision@1.2",
                reason="execution_contract_version")
        require_execution_mode(current, approved.proposal)
        if current.risk_level not in {"low", "high"}:
            raise OptionRevisionStale.for_revision(
                current, "only low-risk standard or high-risk experimental custom options may execute",
                reason="execution_risk")
        if view.lifecycle_status not in {"selected", "materialized"}:
            raise OptionLifecycleTransitionInvalid(
                f"option {option_id} is {view.lifecycle_status}; explicit execution "
                "requires a selected or materialized option",
                option_id=option_id,
                lifecycle_status=view.lifecycle_status,
            )

        binding = self._verify_option_sources(notebook_id, view.current_stored_revision).binding
        bound_operation(current, approved.proposal, binding)
        assert_executable(current, context)

        materialized = self.materialize_option(
            notebook_id,
            option_id,
            context=context,
            trace=trace,
            pins=OptionRevisionPins.from_revision(current),
        )
        view = self.store.read_option(notebook_id, option_id)
        approved_option_revision(operation_record, view)
        authorization = self._build_server_execution_authorization(
            notebook_id, option_id, view=view,
            context=context,
            materialized=materialized,
            operation_record=operation_record,
        )
        try:
            dispatch = self.execution_gateway.dispatch(
                notebook_id=notebook_id,
                option_id=option_id,
                authorization=authorization,
                materialization=materialized.materialization,
                draft=materialized.draft.draft,
                context=context,
            )
        except Exception as error:
            raise OptionExecutionGatewayUnavailable(
                "the trusted capability execution gateway failed before returning a typed dispatch receipt",
                option_id=option_id,
                option_revision=current.option_revision,
                reason="trusted_execution_gateway_error",
            ) from error
        if not isinstance(dispatch, NotebookExecutionDispatch):
            raise OptionExecutionGatewayUnavailable(
                "the trusted capability execution gateway returned an invalid dispatch receipt",
                option_id=option_id,
                option_revision=current.option_revision,
                reason="trusted_execution_gateway_result_invalid",
            )
        if (
            dispatch.authorization_id != authorization.authorization_id
            or dispatch.run_intent_id != authorization.run_intent_id
        ):
            raise OptionRevisionStale.for_revision(
                current, "the capability dispatch receipt is not bound to the server authorization",
                reason="dispatch_receipt_binding")

        self._record_dispatch(view, operation_record, dispatch, trace)
        return dispatch

    def _record_dispatch(self, view, operation_record, dispatch, trace):
        current = view.current_revision
        notebook_id, option_id = view.notebook_id, view.option_id
        identity = dict(option_id=option_id, option_revision=current.option_revision)
        receipt = dict(identity, record_type="capability_dispatch_receipt", operation_record_id=operation_record.record_id,
                       approval_id=operation_record.execution["approval_id"], dispatch=dispatch.to_dict())
        if dispatch.status == "running":
            execution = dict(identity, record_type=RECORD_EXECUTION,
                             execution=execution_for(current, dispatch.run_id).to_dict(),
                             authorization_id=dispatch.authorization_id, dispatch_receipt_ref=dispatch.receipt_ref)
            self._commit_lifecycle(notebook_id, view, [("executing", "system", "capability_dispatch_running")],
                                   dispatch=receipt, after=(execution,), trace=trace)
            return
        if dispatch.status not in {"completed", "failed"}:
            self.store.append_option_records(notebook_id, option_id, (), expected=view, dispatch=receipt)
            return
        required = (
            dispatch.run_id,
            dispatch.attempt_id,
            dispatch.receipt_ref,
            dispatch.completion_ref,
            dispatch.artifact_validation_ref,
            dispatch.object_graph_ref,
        )
        if any(value is None for value in required):
            self.store.append_option_records(notebook_id, option_id, (), expected=view, dispatch=receipt)
            raise OptionRevisionStale.for_revision(
                current, "capability completion receipt is missing server-owned refs",
                reason="capability_dispatch_completion_refs")

        succeeded = dispatch.status == "completed"
        fields = ("attempt_id", "receipt_ref", "completion_ref", "artifact_validation_ref", "object_graph_ref",
                  "assessment_ref", "output_bundle_ref", "attestation_ref")
        result = dict(identity, record_type=RECORD_EXECUTION_RESULT, run_id=dispatch.run_id, committed=succeeded,
                      execution_status="succeeded" if succeeded else "failed",
                      capability_execution={"dispatch_status": dispatch.status,
                                            **{field: getattr(dispatch, field) for field in fields}})
        published = self._finish_execution(
            notebook_id, view, result, reason="capability_cf4_reconciled", retry="capability_cf4_retry",
            dispatch=receipt, trace=trace)
        if published and succeeded:
            self.set_active_head(
                notebook_id,
                dispatch.run_id,
                reason="capability_cf4_reconciled",
                trace=trace,
            )
