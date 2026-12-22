"""Shared confirmation, recovery and result publication for Workbench operations."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import replace
from functools import cached_property
import inspect
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..repository.chains import ChainHeadConflict, ChainStore, ForkStore, RerunExecutor
from .operation_execution import NoopFailpoint, OperationEffect, WorkbenchOperationLifecycle, merge_execution
from .operation_presentation import result_view, bounded_audit_content
from ..repository.operation_records import RECOVERABLE, TERMINAL, OperationRecord, OperationRecordStore
from .operation_registry import OperationRegistry, is_rerun_operation
from ..repository.proposals import HUMAN_REVIEWERS, ProposalDecision, ProposalRevision, ProposalStaleError, ProposalStore
from ..repository.risk import RiskAuthorizationReplay, RiskAuthorizationRequired, RiskAuthorizationStore
from ..analysis_ledger import record_operation
from ..operation_approvals import OperationApprovalError, is_uploaded_fit
from .workflow_operations import WorkflowOperationHandler, WorkflowRecords, operation_execution_key, require_workflow_effect
from .data_effects import DATA_EFFECTS
from ..data_operations.casts import cast_confirmation


_DATA_CHILD_NODE_OPERATIONS = DATA_EFFECTS | {"operation.multi_step"}


def _manual_handler(service, record, *, notebook_service, **options):
    origin = record.preconditions.get("manual_origin", "ui")
    actor, role = {"ui": ("human_ui", "manual_operation"), "cli": ("human_cli", "manual_operation_cli")}.get(origin, (None, None))
    if (record.operation_id != "operation.multi_step" or options["executor_key"] != record.operation_id
            or record.actor_type != actor or service.repository.get_metadata(record.agent_session_id).get("role") != role
            or record.execution.get("capability_notebook_id")):
        raise PermissionError("Manual execution requires a confirmed manual workflow.")
    return WorkflowOperationHandler(service, upload=service.manual_upload, **options)


class OperationReceipts:
    def _append_operation_result(
        self,
        session_id: str,
        record: OperationRecord,
        *,
        outputs: dict[str, Any],
        status: str,
        error: dict[str, Any] | None = None,
    ) -> None:
        payload = {
            "record_id": record.record_id,
            "operation_id": record.operation_id,
            "status": status,
            "outputs": outputs,
            "error": error,
        }
        self.repository.append_once(
            session_id,
            "custom_message",
            {
                "message_type": "operation_result",
                "audience": "model",
                "content": result_view(payload),
                "operation_result": payload,
            },
            key=record.record_id,
            stage="operation_result",
        )

    def _result_session_id(self, record: OperationRecord) -> str:
        child_session_id = record.execution.get("child_session_id")
        if isinstance(child_session_id, str) and (
            self.repository.root
            / "agent-sessions"
            / f"{child_session_id}.meta.json"
        ).exists():
            return child_session_id
        return record.agent_session_id

    def publish_operation_state(self, record: OperationRecord, *, phase: str) -> None:
        if phase not in {"submitted", "running", "completed", "cancelled", "failed"}:
            return
        session_id = record.agent_session_id
        if phase == "failed":
            payload = {"record_id": record.record_id, "error": record.error, **record.execution}
        else:
            payload = {"record_id": record.record_id, "status": record.status, **record.execution, **record.outputs}
        if phase == "completed" and record.operation_id == "graph.fork":
            self.events.emit(session_id, "fork_created", payload, command_id=record.command_id)
        if phase in {"completed", "cancelled", "failed"}:
            self._append_operation_result(self._result_session_id(record), record, outputs=record.outputs,
                                          status=phase, error=None if phase == "completed" else record.error)
        self.events.emit(session_id, f"operation_{phase}", payload, command_id=record.command_id)


class ProposalLifecycle:
    """Resolve active heads, permission decisions and review receipts for the same proposal."""

    def _resolve_chain_head(
        self,
        chain_id: str,
        requested_active_head_run_id: str | None,
    ) -> str | None:
        """Read a managed Chain head without breaking legacy/unit-only callers."""

        try:
            return ChainStore(self.repository.root, create=False).resolve_active_head(
                chain_id,
                requested_active_head_run_id=requested_active_head_run_id,
            )
        except KeyError:
            return requested_active_head_run_id

    @property
    def plan_store(self):
        from ..repository.plans import PlanStore

        return PlanStore(self.repository.root)

    @cached_property
    def selection_guard(self):
        from .analysis_integrity import SelectionGuard

        return SelectionGuard(self.repository)

    def _proposal_scope(self, proposal):
        scope = self.plan_scope
        if scope and "proposal_ref" in scope:
            from ..repository.plans import PlanProposalRef

            if (scope["proposal_ref"] != PlanProposalRef.of(proposal)
                    or scope["session_id"] != proposal.session_id):
                return None
        return scope

    def _permission_request(self, proposal: Any, *, within_budget: bool, scope=None, plan=...):
        from .operation_catalog import request_for_proposal

        if scope is None:
            scope = self._proposal_scope(proposal)
        request = request_for_proposal(self.repository, self.operation_registry, proposal,
                                       within_budget=within_budget, scope=scope, guard=self.selection_guard, plan=plan)
        if request.selection_conflict:
            from ..analysis_ledger import record_selection_refusal
            from .analysis_integrity import SELECTION_REFUSAL
            from ..repository.proposals import operation_ids

            record_selection_refusal(self.repository.root.parent, session_id=proposal.session_id,
                                     proposal_id=proposal.proposal_id, fingerprint=proposal.fingerprint,
                                     origin=request.selection_conflict, operation_ids=operation_ids(proposal),
                                     reason=SELECTION_REFUSAL)
            if self.proposal_store.latest_status(proposal.proposal_id) in {"pending", "plan_prepared"}:
                self.decline_proposal(proposal.proposal_id, actor_type="system", reason=SELECTION_REFUSAL,
                                      expected=(proposal.revision, proposal.fingerprint))
        return request

    def check_permission(self, proposal, *, scope=None, plan=...):
        """Enforce fresh project denies and the selection guard before any new dispatch."""
        from ..operation_approvals import Grants, Mode, Outcome, decide, project_permission_rules

        rules = project_permission_rules(self.repository.root.parent)
        request = self._permission_request(proposal, within_budget=True, scope=scope, plan=plan)
        decision = decide(Mode(self.execution_mode), request, rules,
                          self.session_grants or Grants())
        if decision.outcome == Outcome.DENY or (self.implicit_manual_read and decision.requires_explicit_review):
            raise PermissionError(decision.reason)
        return decision

    def decline_proposal(
        self,
        proposal_id: str,
        *,
        actor_type: str,
        reason: str | None = None,
        expected: tuple[int, str] | None = None,
    ) -> tuple[ProposalDecision, bool]:
        decision, created, last_pending = self.proposal_store.decline_with_status(
            proposal_id,
            actor_type=actor_type,
            reason=reason,
            expected=expected,
        )
        if not created:
            return decision, False
        self.repository.append(
            decision.session_id,
            "custom_message",
            {
                "message_type": "operation_proposal_declined",
                "audience": "model",
                "content": bounded_audit_content(decision.to_dict()),
                "proposal_id": decision.proposal_id,
                "decision": decision.to_dict(),
            },
        )
        self.events.emit(
            decision.session_id,
            "proposal_declined",
            decision.to_dict(),
            command_id=decision.command_id,
        )
        return decision, last_pending

    def _resume_plan_grant(self, store, approvals, proposal, actor_type, context, head):
        from ..repository.plans import proposal_scope

        prior = self.proposal_store.latest_confirmation(proposal.proposal_id)
        if prior is None or prior.status != "confirmed" or prior.actor_type != actor_type:
            raise PermissionError("The approved plan changed before operation authorization.")
        record = self.operation_store.for_confirmation(prior)
        issued = approvals.existing(prior)
        if (issued is None or record is None or record.status != "pending" or not proposal.has_valid_fingerprint()
                or not record.matches_review(proposal) or not record.matches_confirmation(prior)
                or record.execution.get("approval_id", issued["approval_id"]) != issued["approval_id"]):
            raise PermissionError("The approved plan changed without a matching pending grant.")
        approvals.require_live(issued, execution_key=self._operation_execution_key(record))
        self.proposal_store.validate_confirmation_preconditions(proposal.proposal_id,
            current_context_fingerprint=context, current_active_head_run_id=head)
        plan = store.approved_snapshot(proposal.session_id, record.execution.get("confirmed_plan"))
        scope, mismatch = proposal_scope(plan, proposal, self.repository.root.parent, auto=True, ready=True)
        if mismatch:
            raise PermissionError("The original approved source could not be verified.")
        return issued, scope

    @contextmanager
    def _confirmation_authority(self, approvals, latest, actor_type, context, head):
        from ..operation_approvals import Outcome

        human = actor_type in HUMAN_REVIEWERS
        auto_workflow = self.execution_mode == "auto" and latest.operation_id == "operation.multi_step"
        store = self.plan_store
        scope = self._proposal_scope(latest) or {}
        plan = scope.get("plan_snapshot")
        with store.locked(latest.session_id) as current_plan:
            issued = None
            changed = (plan is None or plan.status != "approved" or current_plan != plan
                       or current_plan.delivery_request_sha256 != plan.delivery_request_sha256)
            if (changed and not human and (actor_type == "approved_plan" or auto_workflow)
                    and self.proposal_store.latest_status(latest.proposal_id) == "confirmed"):
                issued, scope = self._resume_plan_grant(store, approvals, latest, actor_type,
                    context, head)
            decision = self.check_permission(latest, scope=scope, plan=current_plan)
            if not human and decision.outcome == Outcome.ASK:
                raise PermissionError(decision.reason)
            if actor_type == "approved_plan" and decision.authority != "approved_plan":
                raise PermissionError("The selected plan no longer authorizes this exact proposal.")
            needs_plan = not human and (decision.authority == "approved_plan" or auto_workflow)
            if needs_plan and changed and issued is None:
                raise PermissionError("The approved plan changed before operation authorization.")
            branch = nullcontext()
            if needs_plan:
                from ..repository.plans import PlanProposalRef, locked_preparation

                retry = OperationRecordStore.record_id_for(latest), "operation_confirmation"
                branch = locked_preparation(self.repository, latest.session_id, PlanProposalRef.of(latest), retry=retry)
            with branch:
                yield current_plan, issued, needs_plan

    def confirm_proposal(
        self,
        proposal_id: str,
        *,
        revision: int,
        fingerprint: str,
        actor_type: str,
        current_context_fingerprint: str | None,
        current_active_head_run_id: str | None,
        reviewed: ProposalRevision | None = None,
    ) -> OperationRecord:
        from ..repository.sessions import require_active_session
        from ..repository.plans import check_receipt_snapshot, receipt_snapshot
        from ..repository.proposals import ProposalConfirmationError
        from ..operation_approvals import OperationApprovalStore

        latest = reviewed or self.proposal_store.latest_revision(proposal_id)
        require_active_session(self.repository, latest.session_id)
        if latest.proposal_id != proposal_id or latest.revision != revision or latest.fingerprint != fingerprint:
            raise ProposalConfirmationError("The proposal revision or fingerprint changed before confirmation.")
        approvals = OperationApprovalStore(self.repository.root)
        with self._confirmation_authority(approvals, latest, actor_type,
                current_context_fingerprint, current_active_head_run_id) as (current_plan, issued, needs_plan):
            try:
                if is_rerun_operation(latest.operation_id) and (project := getattr(self, "data_operation_project_root", None)):
                    from .rerun_service import require_reviewed_input

                    require_reviewed_input(project, latest)
                confirmation = self.proposal_store.confirm(
                    proposal_id, reviewed=latest,
                    revision=revision,
                    fingerprint=fingerprint,
                    actor_type=actor_type,
                    current_context_fingerprint=current_context_fingerprint,
                    current_active_head_run_id=current_active_head_run_id,
                )
            except ProposalStaleError:
                self.events.emit(
                    latest.session_id,
                    "proposal_stale",
                    {"proposal_id": proposal_id, "revision": revision},
                    command_id=latest.command_id,
                )
                raise

            if confirmation.actor_type != actor_type:
                raise PermissionError("The actor differs from the original confirmation.")
            record = self.operation_store.create_pending(confirmation, command_id=confirmation.command_id,
                                                         confirmed_plan=receipt_snapshot(current_plan))
            if needs_plan and issued is None:
                check_receipt_snapshot(record, current_plan)
            approval = issued if issued is not None else approvals.issue(confirmation)
            if record.execution.get("approval_id") != approval["approval_id"]:
                record = self.operation_store.bind_pending(record, approval_id=approval["approval_id"])
        self.repository.append_once(
            confirmation.session_id,
            "custom_message",
            {
                "message_type": "operation_confirmation",
                "audience": "model",
                "content": bounded_audit_content(confirmation.to_dict()),
                "confirmation": confirmation.to_dict(),
                "operation_record_id": record.record_id,
            },
            key=record.record_id, stage="operation_confirmation",
        )
        self.events.emit(
            confirmation.session_id,
            "proposal_confirmed",
            {
                "proposal_id": confirmation.proposal_id,
                "revision": confirmation.revision,
                "fingerprint": confirmation.fingerprint,
                "operation_record_id": record.record_id,
            },
            command_id=confirmation.command_id,
        )
        return record


class OperationService(ProposalLifecycle, WorkflowRecords, OperationReceipts):
    """Keep approval and execution on the same durable record across entry points."""

    def __init__(self, repository, events, *, proposal_store=None, operation_store=None,
                 operation_registry=None, failpoint=None, risk_authorization_store=None,
                 handler_factory=_manual_handler, terminal_observer=None, manual_upload=None, implicit_manual_read=False):
        self.repository = repository
        self.events = events
        self.proposal_store = proposal_store or ProposalStore(repository.root)
        self.operation_store = operation_store or OperationRecordStore(repository.root)
        self.operation_registry = operation_registry if operation_registry is not None else OperationRegistry()
        self.failpoint = failpoint or NoopFailpoint()
        self.risk_authorization_store = risk_authorization_store or RiskAuthorizationStore(repository.root)
        self.chain_store = ChainStore(repository.root)
        self.fork_store = ForkStore(repository.root)
        self.execution_mode = "ask"
        self.session_grants = None
        self.plan_scope = None
        self._handler_factory = handler_factory
        self.manual_upload = manual_upload
        self.implicit_manual_read = implicit_manual_read
        self._terminal_observer = terminal_observer
        self._lease_owner = f"agent:{uuid4().hex}"

    _operation_execution_key = staticmethod(operation_execution_key)

    def require_fit_effect(self, record, proposal, confirmation):
        require_workflow_effect(self.operation_store.root.parent, record, proposal, confirmation)

    async def _commit_domain_state(
        self,
        record: OperationRecord,
        *,
        effect: OperationEffect,
    ) -> OperationEffect:
        """Commit or fail domain state after the effect identity is durable."""

        execution = merge_execution(record.execution, effect.execution)
        bindings = {**(record.execution.get("bindings") or {}), **effect.bindings}

        child_chain_id = execution.get("child_chain_id") or bindings.get(
            "child_chain_id"
        )
        fork_id = execution.get("fork_id") or bindings.get("fork_id")
        result = replace(effect, execution=execution)
        if effect.status == "failed":
            self._fail_children(child_chain_id, fork_id, effect.error or {"type": "OperationFailed"})
            return result
        if not isinstance(child_chain_id, str) or not child_chain_id:
            if is_uploaded_fit(record) or record.operation_id in _DATA_CHILD_NODE_OPERATIONS:
                return result
            from ..research_specifications import EXPORTS
            if record.operation_id in EXPORTS:
                return result
            raise ValueError("completed operation has no child chain")
        if not isinstance(fork_id, str) or not fork_id:
            raise ValueError("completed operation has no fork")
        if is_rerun_operation(record.operation_id):
            target_run_id = effect.outputs.get("target_run_id") or bindings.get(
                "child_run_id"
            )
        else:
            target_run_id = execution.get("source_run_id") or record.target.get(
                "run_id"
            )
        if not isinstance(target_run_id, str) or not target_run_id:
            raise ValueError("completed operation has no active-head run")
        self.chain_store.activate(child_chain_id, active_head_run_id=target_run_id)
        self.fork_store.activate(fork_id)
        return result

    def _fail_children(self, child_id, fork_id, error):
        for store, identifier in ((self.chain_store, child_id), (self.fork_store, fork_id)):
            if isinstance(identifier, str) and identifier:
                try:
                    store.fail(identifier, error=error)
                except KeyError:
                    pass

    @contextmanager
    def preparation_permit(self, record, **bindings):
        from ..operation_approvals import OperationApprovalStore
        from ..repository.chains import session_owns_chain
        from ..repository.proposals import ProposalConfirmationError
        from ..repository.sessions import AnalysisHistoryError, require_active_session

        try:
            require_active_session(self.repository, record.agent_session_id)
            if not session_owns_chain(self.repository, session_id=record.agent_session_id, chain_id=record.chain_id):
                raise ProposalStaleError("The approved session no longer owns this chain.")
            head = self._resolve_chain_head(record.chain_id, record.preconditions.get("active_head_run_id"))
            proposal, confirmation = self.proposal_store.confirmed_review(record.proposal_id,
                current_context_fingerprint=record.preconditions.get("context_fingerprint"),
                current_active_head_run_id=head)
        except (KeyError, ChainHeadConflict, AnalysisHistoryError, ProposalConfirmationError) as error:
            raise ProposalStaleError("The operation lost its approved session or source.") from error
        if not record.matches_confirmation(confirmation):
            raise ProposalStaleError("The operation no longer matches its confirmation.")
        self.check_permission(proposal)
        approvals = OperationApprovalStore(self.repository.root)
        with approvals.preparation_permit(confirmation, record.execution.get("approval_id")):
            with self.operation_store.pending_permit(record, **bindings) as prepared:
                yield prepared

    def reject_preparation(self, record, *, error):
        if isinstance(error, (PermissionError, OperationApprovalError, ProposalStaleError)):
            code = ("OPERATION_PERMISSION_DENIED" if isinstance(error, PermissionError) else
                    "OPERATION_APPROVAL_INVALID" if isinstance(error, OperationApprovalError) else "AGENT_PROPOSAL_STALE")
            error = {"type": type(error).__name__, "phase": "prepare", "code": code}
        rejected, changed = self.operation_store.fail_pending(record, error)
        if changed:
            record_operation(self.repository.root.parent, rejected, repository=self.repository)
            self.publish_operation_state(rejected, phase="failed")
        return rejected

    def _fail_operation(
        self,
        record: OperationRecord,
        *,
        error: dict[str, Any],
    ) -> OperationRecord:
        """Persist a failed operation and preserve its original evidence."""

        execution = record.execution
        self._fail_children(execution.get("child_chain_id"), execution.get("fork_id"), error)
        record = self.operation_store.append_status(
            record.record_id,
            "failed",
            execution=execution,
            outputs=record.outputs,
            verification=record.verification,
            error=error,
        )
        self.publish_operation_state(record, phase="failed")
        return record

    def _bind_risk(self, record, risk_authorization_id, risk_authorization_token, current_active_head_run_id):
        if (risk_authorization_id is None) != (risk_authorization_token is None):
            raise RiskAuthorizationRequired(
                "risk authorization id and token must be provided together"
            )
        if risk_authorization_id is not None and risk_authorization_token is not None:
            key = self._operation_execution_key(record)
            existing_authorization_id = record.execution.get("risk_authorization_id")
            if (
                existing_authorization_id is not None
                and existing_authorization_id != risk_authorization_id
            ):
                try:
                    existing_authorization = self.risk_authorization_store.read(
                        str(existing_authorization_id)
                    )
                except (KeyError, ValueError, FileNotFoundError) as exc:
                    raise RiskAuthorizationRequired(
                        "the operation's existing risk authorization is unavailable"
                    ) from exc
                if existing_authorization.get("status") == "consumed":
                    raise RiskAuthorizationReplay(
                        "the operation already has a consumed risk authorization"
                    )
            record = self.operation_store.bind_risk_authorization(
                record.record_id,
                risk_authorization_id,
            )
            self.risk_authorization_store.consume(
                risk_authorization_id,
                token=risk_authorization_token,
                operation_id=record.operation_id,
                operation_version=record.operation_version,
                proposal_id=record.proposal_id,
                revision=record.proposal_revision,
                fingerprint=record.proposal_fingerprint,
                session_id=record.agent_session_id,
                chain_id=record.chain_id,
                active_head_run_id=str(current_active_head_run_id or ""),
                execution_key=key,
            )
        return record

    @cast_confirmation(reuse=True)
    async def execute_confirmed_operation(
        self,
        record_id: str,
        *,
        project_root: Path | str,
        current_context_fingerprint: str | None,
        current_active_head_run_id: str | None,
        allow_recovery: bool = False,
        rerun_executor: RerunExecutor | None = None,
        risk_authorization_id: str | None = None,
        risk_authorization_token: str | None = None,
        notebook_service=None,
    ) -> OperationRecord:
        """Execute one confirmed record through the shared lifecycle entry point."""

        record = self.operation_store.get(record_id)
        if record.status in TERMINAL:
            if self._terminal_observer is not None:
                record = self._terminal_observer(record, project_root=project_root)
            record_operation(project_root, record, repository=self.repository)
            return record
        if (
            not allow_recovery
            and record.status in RECOVERABLE
            and record.execution.get("execution_key")
        ):
            return record
        definition = self.operation_registry.require(
            record.operation_id,
            record.operation_version,
        )
        if not is_uploaded_fit(record):
            try:
                current_active_head_run_id = self._resolve_chain_head(
                    record.chain_id,
                    current_active_head_run_id,
                )
            except ChainHeadConflict as exc:
                raise ProposalStaleError(str(exc)) from exc
        if definition.requires_risk_authorization:
            record = self._bind_risk(record, risk_authorization_id, risk_authorization_token, current_active_head_run_id)
        handler = self._handler_factory(
            self, record, notebook_service=notebook_service,
            executor_key=definition.executor_key,
            project_root=project_root,
            current_context_fingerprint=current_context_fingerprint,
            current_active_head_run_id=current_active_head_run_id,
            rerun_executor=rerun_executor,
        )
        if record.execution.get("capability_notebook_id") and allow_recovery:
            record = handler.restore_receipt_binding(record)
        lifecycle = WorkbenchOperationLifecycle(
            project_root=Path(project_root),
            operation_store=self.operation_store,
            operation_registry=self.operation_registry,
            handlers={definition.executor_key: handler},
            lease_owner=self._lease_owner,
            failpoint=self.failpoint,
            risk_authorization_store=self.risk_authorization_store,
        )
        from ..data_operations import DataColumnCastValidationError
        from ..data_operations.source_cache import workflow_source_scope
        from ..research_contracts import workflow_compilation

        with workflow_compilation(), workflow_source_scope(
            enabled=definition.executor_key == "operation.multi_step",
            reuse="manual_request" in record.preconditions or "notebook_provenance" in record.execution.get("workflow_bindings", {}),
        ):
            if allow_recovery and record.status != "recovering":
                validation = handler.validate(record)
                if inspect.isawaitable(validation):
                    await validation
                record = self.operation_store.append_status(
                    record.record_id,
                    "recovering",
                    execution=record.execution,
                    outputs=record.outputs,
                    diff_ref=record.diff_ref,
                    verification=record.verification,
                    error=record.error,
                )
            try:
                terminal = await lifecycle.execute(record_id)
            except DataColumnCastValidationError as exc:
                current = self.operation_store.get(record_id)
                if current.status != "pending":
                    raise
                return self.reject_preparation(current, error={
                    "type": "DataColumnCastValidationError", "phase": "validate",
                    "code": "WORKFLOW_SOURCE_INVALID", "message": str(exc)})
        record_operation(project_root, terminal, repository=self.repository)
        return terminal
