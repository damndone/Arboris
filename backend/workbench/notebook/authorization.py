"""service authorization: methods over the existing shared state."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence
from ..contracts.agent.notebook_option import NotebookOptionRevisionV12, OptionExecution
from ..capability_factory.execution_authorization import ExecutionAuthorizationError, OptionExecutionAuthorization, OptionExecutionAuthorizationStore
from ..custom_capability.canonical import domain_digest
from .context import NotebookPlanningContextV1
from .trace import TraceWriter
from .errors import OptionLifecycleTransitionInvalid, OptionMaterializationRequired, OptionRevisionStale
from .lifecycle import (
    _DECISION_TO_LIFECYCLE, assert_executable, execution_binding_fields, execution_for,
    require_execution_mode, trace_execution_start, require_confirmable,
)
from .proposal import OptionRevisionPins
from .store import RECORD_EXECUTION, OptionView


class ServiceAuthorization:
    def confirm_option(
        self,
        notebook_id: str,
        option_id: str,
        *,
        pins: OptionRevisionPins,
        context: NotebookPlanningContextV1,
        trace: TraceWriter | None = None,
    ) -> dict[str, Any]:
        """Confirm the reviewed revision through its existing lifecycle."""

        view = self.store.read_option(notebook_id, option_id)
        fields = dict(option_revision=pins.option_revision, proposal_id=pins.proposal_id,
                      proposal_revision=pins.proposal_revision, context=context, trace=trace)
        if view.current_stored_revision.proposal.operation_id == "operation.multi_step":
            return self.confirm_and_execute_workflow(notebook_id, option_id, **fields)
        if view.current_revision.materializable:
            return self.materialize_option(notebook_id, option_id, context=context, trace=trace, pins=pins).to_dict()
        execution = self.confirm(notebook_id, option_id, **fields)
        return {"execution": execution.to_dict()}

    def materialize_option(
        self,
        notebook_id: str,
        option_id: str,
        *,
        context: NotebookPlanningContextV1,
        trace: TraceWriter | None = None,
        pins: OptionRevisionPins | None = None,
    ):
        """Materialize one selected v1.1 Option into a bound Pipeline Draft."""

        from .materialization import NotebookOptionMaterializer

        return NotebookOptionMaterializer(self).materialize(
            notebook_id,
            option_id,
            context=context,
            trace=trace,
            pins=pins,
        )


    def authorize_option_execution(
        self,
        notebook_id: str,
        option_id: str,
        *,
        context: NotebookPlanningContextV1,
        authorization: OptionExecutionAuthorization,
    ) -> OptionExecutionAuthorization:
        """Verify risk, freshness, capability and approval before saving a receipt without dispatch."""
        if not isinstance(authorization, OptionExecutionAuthorization):
            raise TypeError("authorization must be OptionExecutionAuthorization")

        view = self.store.read_option(notebook_id, option_id)
        current = view.current_revision
        if authorization.notebook_id != notebook_id or authorization.option_id != option_id:
            raise OptionRevisionStale.for_revision(
                current, "authorization does not identify the current notebook option",
                reason="authorization_option_identity")
        if authorization.option_revision != current.option_revision:
            raise OptionRevisionStale.for_revision(
                current, "authorization option revision is stale",
                reason="authorization_option_revision")
        if not isinstance(current, NotebookOptionRevisionV12):
            raise OptionRevisionStale.for_revision(
                current, "confirm_and_execute requires NotebookOptionRevision@1.2",
                reason="authorization_contract_version")
        proposal = view.current_stored_revision.proposal
        expected_mode = require_execution_mode(current, proposal)
        if (
            authorization.execution_mode != expected_mode
            or authorization.risk_level != current.risk_level
        ):
            raise OptionRevisionStale.for_revision(
                current, "authorization execution mode or risk does not match the server-approved option",
                reason="authorization_risk")
        if view.lifecycle_status not in {"selected", "materialized"}:
            raise OptionLifecycleTransitionInvalid(
                f"option {option_id} is {view.lifecycle_status}; user confirmation "
                "requires the selected or materialized lifecycle state",
                option_id=option_id,
                lifecycle_status=view.lifecycle_status,
            )

        assert_executable(current, context)
        binding = self._verify_option_sources(notebook_id, view.current_stored_revision).binding
        if binding is None:
            raise OptionRevisionStale.for_revision(
                current, "authorization requires a current server-owned capability binding",
                reason="authorization_binding_unavailable")
        expected = execution_binding_fields(current, binding, proposal)
        mismatches = [field for field, value in expected.items() if getattr(authorization, field) != value]
        if mismatches:
            raise OptionRevisionStale.for_revision(
                current, "authorization binding does not match the current option: "
                + ", ".join(sorted(mismatches)),
                reason="authorization_binding")

        try:
            store = OptionExecutionAuthorizationStore(self.project_root)
            store.require_operation_approval(authorization)
            return store.issue(authorization)
        except ExecutionAuthorizationError as error:
            raise OptionRevisionStale.for_revision(
                current, "authorization receipt could not be persisted",
                reason="authorization_receipt_invalid") from error


    def _build_server_execution_authorization(
        self,
        notebook_id: str,
        option_id: str,
        *,
        context: NotebookPlanningContextV1,
        materialized: Any,
        operation_record,
        view: OptionView,
    ) -> OptionExecutionAuthorization:
        """Create the authorization envelope only from persisted server facts."""

        current = view.current_revision
        if not isinstance(current, NotebookOptionRevisionV12):
            raise OptionRevisionStale.for_revision(
                current, "server execution authorization requires NotebookOptionRevision@1.2",
                reason="authorization_contract_version")
        binding = self._assert_current_capability_binding(current)
        if binding is None:
            raise OptionRevisionStale.for_revision(
                current, "server execution authorization requires a current capability binding",
                reason="authorization_binding_unavailable")
        reference = binding.content_digest
        persisted_materialization = materialized.materialization
        persisted_draft = materialized.draft
        if (
            persisted_materialization.option_id != option_id
            or persisted_materialization.option_revision != current.option_revision
            or persisted_materialization.capability_resolution_binding_ref != reference
            or persisted_materialization.draft_id != persisted_draft.draft["draft_id"]
            or persisted_materialization.draft_hash != persisted_draft.draft_hash
        ):
            raise OptionRevisionStale.for_revision(
                current, "materialization provenance does not match the current capability option",
                reason="authorization_materialization_binding")

        proposal = view.current_stored_revision.proposal
        seed = domain_digest(
            "workbench.notebook.confirm_and_execute/v1",
            {
                "notebook_id": notebook_id,
                "option_id": option_id,
                "option_revision": current.option_revision,
                "materialization_id": persisted_materialization.materialization_id,
                "draft_hash": persisted_materialization.draft_hash,
                "binding_ref": reference,
            },
        ).split(":", 1)[-1]
        authorization_id = f"auth_{seed}"
        idempotency_key = f"confirm-and-execute-{seed}"
        try:
            existing = OptionExecutionAuthorizationStore(self.project_root).read(
                authorization_id
            )
        except KeyError:
            existing = None
        draft_hash = persisted_materialization.draft_hash
        if isinstance(draft_hash, str) and not draft_hash.startswith("sha256:"):
            if len(draft_hash) != 64 or any(
                char not in "0123456789abcdef" for char in draft_hash
            ):
                raise OptionRevisionStale.for_revision(
                    current, "the persisted Draft hash is not a lowercase SHA-256 digest",
                    reason="authorization_draft_hash_invalid")
            draft_hash = f"sha256:{draft_hash}"
        issued_at = existing.issued_at if existing is not None else datetime.now(timezone.utc)
        expires_at = existing.expires_at if existing is not None else issued_at + timedelta(minutes=5)
        from ..services.operation_execution import execution_key
        authorization = OptionExecutionAuthorization(
            approval_id=operation_record.execution["approval_id"],
            approval_proposal_id=operation_record.proposal_id,
            approval_fingerprint=operation_record.proposal_fingerprint,
            approval_execution_key=execution_key(proposal_id=operation_record.proposal_id,
                revision=operation_record.proposal_revision, fingerprint=operation_record.proposal_fingerprint),
            authorization_id=authorization_id,
            notebook_id=notebook_id,
            option_id=option_id,
            option_revision=current.option_revision,
            **execution_binding_fields(current, binding, proposal),
            materialization_id=persisted_materialization.materialization_id,
            draft_id=persisted_materialization.draft_id,
            draft_hash=draft_hash,
            run_intent_id=f"intent_{seed}",
            execution_mode=require_execution_mode(current, proposal),
            risk_level=current.risk_level,
            idempotency_key=idempotency_key,
            issued_at=issued_at,
            expires_at=expires_at,
        )
        if existing is not None:
            if existing.payload_digest != authorization.payload_digest:
                raise OptionRevisionStale.for_revision(
                    current, "the deterministic capability authorization is bound to different server facts",
                    reason="authorization_payload_mismatch")
            if existing.status == "issued":
                return self.authorize_option_execution(
                    notebook_id,
                    option_id,
                    context=context,
                    authorization=existing,
                )
            if existing.status in {"dispatch_reserved", "running"}:
                return existing
            raise OptionRevisionStale.for_revision(
                current, "the deterministic capability authorization has reached a terminal state",
                reason="authorization_already_progressed")
        return self.authorize_option_execution(
            notebook_id,
            option_id,
            context=context,
            authorization=authorization,
        )


    def record_decision(
        self,
        notebook_id: str,
        option_id: str,
        *,
        decision: str,
        actor: str,
        edited_fields: Sequence[str] | None = None,
        note_ref: str | None = None,
        trace: TraceWriter | None = None,
    ) -> OptionView:
        """Record what the user did. A decision is an observation, not a label.

        Nothing here carries reward/score/correctness; the Gate 3 schema refuses
        those outright (DEC-TRACE-001), and this method has no parameter that
        could smuggle one in.
        """

        view = self.store.read_option(notebook_id, option_id)
        current = view.current_revision
        target = _DECISION_TO_LIFECYCLE.get(decision)
        if target is not None and target != view.lifecycle_status:
            self._transition(
                notebook_id,
                view,
                to_status=target,
                actor=actor,
                reason=f"user_{decision}",
                trace=trace,
            )
        if trace is not None:
            payload: dict[str, Any] = {
                "option_id": option_id,
                "option_revision": current.option_revision,
                "decision": decision,
            }
            if edited_fields:
                payload["edited_fields"] = list(edited_fields)
            if note_ref:
                payload["note_ref"] = note_ref
            trace.emit("user.decision.recorded", payload=payload)
        return self.store.read_option(notebook_id, option_id)


    def confirm(
        self,
        notebook_id: str,
        option_id: str,
        *,
        option_revision: int,
        proposal_id: str,
        proposal_revision: int,
        context: NotebookPlanningContextV1,
        trace: TraceWriter | None = None,
    ) -> OptionExecution:
        """Recompute admission using the current context and the original proposal revision."""
        view = self.store.read_option(notebook_id, option_id)
        current = view.current_revision

        if option_revision != current.option_revision:
            raise OptionRevisionStale(
                f"option {option_id} is at revision {current.option_revision}; "
                f"revision {option_revision} can no longer be executed",
                option_id=option_id,
                requested_revision=option_revision,
                current_revision=current.option_revision,
                reason="superseded_revision",
            )
        OptionRevisionPins(option_revision, proposal_id, proposal_revision).require_current(
            current,
            message=(
                f"option {option_id} revision {option_revision} pins proposal "
                f"{current.typed_proposal_id}@{current.typed_proposal_revision}, not "
                f"{proposal_id}@{proposal_revision}"
            ),
        )

        if current.materializable:
            raise OptionMaterializationRequired(
                f"option {option_id} revision {option_revision} requires a "
                "persisted OptionMaterialization record before execution",
                option_id=option_id,
                option_revision=option_revision,
                contract_version=current.contract_version,
            )

        assert_executable(current, context)

        require_confirmable(view)
        execution = execution_for(current)
        self._begin_execution(notebook_id, view, trace=trace, receipt={
            "record_type": RECORD_EXECUTION, "option_id": option_id, "option_revision": current.option_revision,
            "execution": execution.to_dict(), "confirmed_context_id": context.context_id,
        })
        trace_execution_start(trace, current)
        return execution
