"""Persisted capability dispatch, lease management and terminal reconciliation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ..custom_capability.canonical import domain_digest
from .artifact_validation import (
    ARTIFACT_CONTRACT_V11, ARTIFACT_CONTRACT_V11_PROFILE, FAILED, PASSED, PASSED_WITH_WARNINGS,
    ArtifactContractValidationV11, ExecutionReceiptError, receipt_digest as _digest, receipt_text as _text,
    validate_artifact_contract_v11,
)
from .trace_contracts import CapabilityTraceEvent, build_trace_event


def _identifier(value: Any, field: str, *, maximum: int = 512) -> str:
    text = _text(value, field, maximum=maximum)
    if text in {".", ".."} or "/" in text or "\\" in text:
        raise ExecutionReceiptError(f"{field} must be path-safe")
    return text


def derive_stable_side_effect_ref(
    *,
    namespace: str,
    derivation_revision: int,
    producer_revision: int,
    slot_mapping_revision: int,
    stable_key: str,
) -> str:
    """Derive a content identity without allowing a raw path or author order."""

    namespace = _text(namespace, "namespace")
    stable_key = _text(stable_key, "stable_key")
    if any(separator in namespace or separator in stable_key for separator in ("/", "\\")):
        raise ExecutionReceiptError("stable side-effect identities cannot contain paths")
    for value, field in (
        (derivation_revision, "derivation_revision"),
        (producer_revision, "producer_revision"),
        (slot_mapping_revision, "slot_mapping_revision"),
    ):
        if type(value) is not int or value < 1:
            raise ExecutionReceiptError(f"{field} must be a positive integer")
    return domain_digest(
        "workbench.capability_factory.side_effect_ref/v1",
        {
            "namespace": namespace,
            "derivation_revision": derivation_revision,
            "producer_revision": producer_revision,
            "slot_mapping_revision": slot_mapping_revision,
            "stable_key": stable_key,
        },
    )


TERMINAL_RECONCILIATION_CONTRACT_VERSION = "TerminalSideEffectReconciliation@1.0"


_RECONCILIATION_FIELDS = ("attempt_ref", "authorization_id", "lease_epoch", "artifact_aggregate_ref",
                          "object_graph_ref", "trace_event_ref", "artifact_reconciled", "graph_reconciled",
                          "trace_reconciled")


@dataclass(frozen=True, slots=True)
class TerminalSideEffectReconciliation:
    """Trusted proof that all terminal side-effect families were reconciled."""

    attempt_ref: str
    authorization_id: str
    lease_epoch: int
    artifact_aggregate_ref: str
    object_graph_ref: str
    trace_event_ref: str
    artifact_reconciled: bool
    graph_reconciled: bool
    trace_reconciled: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "attempt_ref", _digest(self.attempt_ref, "attempt_ref"))
        object.__setattr__(self, "authorization_id", _identifier(self.authorization_id, "authorization_id"))
        if type(self.lease_epoch) is not int or self.lease_epoch < 1:
            raise ExecutionReceiptError("lease_epoch must be a positive integer")
        for field in ("artifact_aggregate_ref", "object_graph_ref", "trace_event_ref"):
            object.__setattr__(self, field, _digest(getattr(self, field), field))
        for field in ("artifact_reconciled", "graph_reconciled", "trace_reconciled"):
            if type(getattr(self, field)) is not bool:
                raise ExecutionReceiptError(f"{field} must be boolean")

    def _payload(self):
        return {"contract_version": TERMINAL_RECONCILIATION_CONTRACT_VERSION,
                **{key: getattr(self, key) for key in _RECONCILIATION_FIELDS}}

    @property
    def content_digest(self) -> str:
        return domain_digest("workbench.capability_factory.terminal_side_effect_reconciliation/v1", self._payload())

    def to_dict(self) -> dict[str, Any]:
        return {**self._payload(), "content_digest": self.content_digest}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "TerminalSideEffectReconciliation":
        expected = {"contract_version", *_RECONCILIATION_FIELDS, "content_digest"}
        if not isinstance(value, Mapping) or set(value) != expected:
            raise ExecutionReceiptError("terminal reconciliation fields are invalid")
        if value["contract_version"] != TERMINAL_RECONCILIATION_CONTRACT_VERSION:
            raise ExecutionReceiptError("terminal reconciliation contract is unsupported")
        result = cls(**{key: value[key] for key in _RECONCILIATION_FIELDS})
        if value["content_digest"] != result.content_digest:
            raise ExecutionReceiptError("terminal reconciliation content digest mismatch")
        return result

    def assert_matches(
        self,
        *,
        attempt_ref: str,
        authorization_id: str,
        lease_epoch: int,
        artifact_aggregate_ref: str,
        object_graph_ref: str,
    ) -> None:
        if self.attempt_ref != _digest(attempt_ref, "attempt_ref"):
            raise ExecutionReceiptError("terminal reconciliation is bound to another attempt")
        if self.authorization_id != _identifier(authorization_id, "authorization_id"):
            raise ExecutionReceiptError("terminal reconciliation is bound to another authorization")
        if self.lease_epoch != lease_epoch:
            raise ExecutionReceiptError("terminal reconciliation lease epoch does not match")
        if self.artifact_aggregate_ref != _digest(artifact_aggregate_ref, "artifact_aggregate_ref"):
            raise ExecutionReceiptError("terminal reconciliation artifact aggregate does not match")
        if self.object_graph_ref != _digest(object_graph_ref, "object_graph_ref"):
            raise ExecutionReceiptError("terminal reconciliation graph reference does not match")
        if not (self.artifact_reconciled and self.graph_reconciled and self.trace_reconciled):
            raise ExecutionReceiptError("terminal reconciliation has unreconciled side effects")


@dataclass(frozen=True, slots=True)
class CapabilityDispatchReceipt:
    """The unique control-plane handoff from authorization to one attempt."""

    authorization_id: str
    authorization_payload_digest: str
    intent_digest: str
    reservation_id: str
    attempt_id: str
    lease_epoch: int
    status: str
    plan_digest: str

    def __post_init__(self) -> None:
        for field in ("authorization_id", "reservation_id", "attempt_id"):
            object.__setattr__(self, field, _identifier(getattr(self, field), field))
        for field in (
            "authorization_payload_digest",
            "intent_digest",
            "plan_digest",
        ):
            object.__setattr__(self, field, _digest(getattr(self, field), field))
        if type(self.lease_epoch) is not int or self.lease_epoch < 1:
            raise ExecutionReceiptError("lease_epoch must be a positive integer")
        if self.status not in {"dispatch_reserved", "running", "dispatch_unknown", "failed", "consumed"}:
            raise ExecutionReceiptError("dispatch receipt status is unsupported")

    @property
    def content_digest(self) -> str:
        return domain_digest("workbench.capability_factory.capability_dispatch_receipt/v1", _dispatch_payload(self))

    def to_dict(self) -> dict[str, Any]:
        return {"contract_version": "CapabilityDispatchReceipt@1.0", **_dispatch_payload(self),
                "content_digest": self.content_digest}


def _dispatch_payload(receipt):
    return {
        "authorization_id": receipt.authorization_id,
        "authorization_payload_digest": receipt.authorization_payload_digest,
        "intent_digest": receipt.intent_digest,
        "reservation_id": receipt.reservation_id,
        "attempt_id": receipt.attempt_id,
        "lease_epoch": receipt.lease_epoch,
        "status": receipt.status,
        "plan_digest": receipt.plan_digest,
    }


def _advance(receipt, *, lease_epoch, status):
    payload = _dispatch_payload(receipt)
    payload.update(lease_epoch=lease_epoch, status=status)
    return CapabilityDispatchReceipt(**payload)


def _require_plan(history, receipt):
    reserved = next((row for row in history if row.status == "dispatch_reserved"), None)
    metadata = dict(reserved.transition_metadata) if reserved else {}
    if metadata.get("reservation_id") != receipt.reservation_id:
        raise ExecutionReceiptError("dispatch receipt reservation does not match authorization")
    if "plan_digest" not in metadata:
        if receipt.status == "dispatch_reserved":
            raise ExecutionReceiptError("Legacy reservation has no verified plan. Reconcile the existing attempt before dispatch.")
        return
    if metadata["plan_digest"] != receipt.plan_digest:
        raise ExecutionReceiptError("dispatch receipt is bound to another plan")
    if metadata.get("attempt_id") != receipt.attempt_id or metadata.get("intent_digest") != receipt.intent_digest:
        raise ExecutionReceiptError("dispatch receipt is bound to another attempt or intent")


def _check_intent(authorization, intent, plan):
    if plan.intent_digest != intent.content_digest or plan.operation_id != intent.operation_id:
        raise ExecutionReceiptError("dispatch plan does not match intent")
    if plan.implementation_digest != authorization.capability_ref:
        raise ExecutionReceiptError("dispatch plan implementation does not match authorization")
    if (authorization.run_intent_id != intent.intent_id
            or authorization.capability_resolution_binding_ref != intent.binding_ref
            or any(getattr(authorization, key) != getattr(intent, key) for key in (
                "draft_id", "draft_hash", "binding_revision", "operation_id", "input_graph_fingerprint",
                "bundle_ref", "evidence_ref", "admission_ref", "runtime_policy_ref"))):
        raise ExecutionReceiptError("authorization binding does not match the prepared intent")


class CapabilityDispatchCoordinator:
    """Linearize claim, reservation, and durable attempt creation.

    This class has no process or network dependency.  The only method that
    advances to ``running`` accepts an executor-supplied handle; that handle
    must come from the trusted B1 broker in a later host-specific adapter.
    """

    def __init__(
        self,
        *,
        authorization_store: Any,
        control_store: Any,
        supervisor_store: Any,
        trace_sink: Callable[[CapabilityTraceEvent], None] | None = None,
    ) -> None:
        from .control import ExecutionControlStore
        from .execution_authorization import OptionExecutionAuthorizationStore
        from .supervisor import DurableSupervisorStore

        if not isinstance(authorization_store, OptionExecutionAuthorizationStore):
            raise ExecutionReceiptError("authorization_store is invalid")
        if not isinstance(control_store, ExecutionControlStore):
            raise ExecutionReceiptError("control_store is invalid")
        if not isinstance(supervisor_store, DurableSupervisorStore):
            raise ExecutionReceiptError("supervisor_store is invalid")
        self.authorization_store = authorization_store
        self.control_store = control_store
        self.supervisor_store = supervisor_store
        self.trace_sink = trace_sink

    def _emit_trace(self, event_type: str, payload: Mapping[str, Any]) -> None:
        if self.trace_sink is not None:
            self.trace_sink(build_trace_event(event_type=event_type, payload=payload))

    def _assert_receipt_binding(
        self,
        receipt: CapabilityDispatchReceipt,
        *,
        allow_prior_lease_epoch: bool = False,
    ) -> tuple[Any, Any]:
        """Join the receipt to the current authorization and attempt journals.

        A receipt is an untrusted transport value even when it originated from
        this coordinator.  Every consumer must rejoin it to both durable
        records before changing either journal; otherwise a valid handle or
        artifact could be attached to a different authorization or intent.
        """

        from .execution_authorization import OptionExecutionAuthorization

        if not isinstance(receipt, CapabilityDispatchReceipt):
            raise ExecutionReceiptError("dispatch receipt is invalid")
        try:
            history = self.authorization_store.history(receipt.authorization_id)
            authorization = history[-1]
            attempt = self.supervisor_store.read(receipt.attempt_id)
        except Exception as error:
            raise ExecutionReceiptError("dispatch receipt references an unavailable journal record") from error
        if not isinstance(authorization, OptionExecutionAuthorization):
            raise ExecutionReceiptError("authorization receipt is invalid")
        _require_plan(history, receipt)
        if (attempt.authorization_payload_digest != receipt.authorization_payload_digest
                or authorization.payload_digest != receipt.authorization_payload_digest):
            raise ExecutionReceiptError("dispatch receipt authorization payload does not match")
        if authorization.status != receipt.status:
            raise ExecutionReceiptError("dispatch receipt status does not match authorization")
        if attempt.authorization_id != receipt.authorization_id:
            raise ExecutionReceiptError("dispatch receipt attempt is bound to another authorization")
        if attempt.reservation_id != receipt.reservation_id:
            raise ExecutionReceiptError("dispatch receipt reservation does not match attempt")
        if attempt.intent_digest != receipt.intent_digest:
            raise ExecutionReceiptError("dispatch receipt intent does not match attempt")
        if not allow_prior_lease_epoch and authorization.lease_epoch != receipt.lease_epoch:
            raise ExecutionReceiptError("dispatch receipt lease epoch does not match authorization")
        if attempt.lease_epoch != receipt.lease_epoch:
            if not allow_prior_lease_epoch or attempt.lease_epoch != receipt.lease_epoch + 1:
                raise ExecutionReceiptError("dispatch receipt lease epoch does not match attempt")
        allowed_attempt_statuses = {
            "dispatch_reserved": frozenset({"reserved", "spawn_requested", "spawn_acknowledged"}),
            "running": frozenset({"spawn_acknowledged", "running", "terminated", "failed", "dispatch_unknown", "consumed"}),
            "dispatch_unknown": frozenset({"dispatch_unknown"}),
            "failed": frozenset({"failed"}),
            "consumed": frozenset({"consumed"}),
        }
        if attempt.status not in allowed_attempt_statuses[receipt.status]:
            raise ExecutionReceiptError("dispatch receipt status does not match attempt")
        return authorization, attempt

    def reserve(
        self,
        *,
        authorization: Any,
        intent: Any,
        plan: Any,
        expectations: tuple[Any, ...] | list[Any],
        owner_id: str,
        lease_seconds: int,
        attempt_id: str,
        lease_epoch: int,
        executor_idempotency_key: str,
        reservation_id: str,
        reservation_idempotency_key: str,
        authorization_validity_revision: int = 1,
        now: Any = None,
    ) -> CapabilityDispatchReceipt:
        from .dispatch import DispatchReservation, PreparedRunIntent
        from .custom_dispatcher import CustomDispatchPlan
        from .execution_authorization import ExecutionAuthorizationError, OptionExecutionAuthorization

        if not isinstance(authorization, OptionExecutionAuthorization):
            raise ExecutionReceiptError("authorization is invalid")
        if not isinstance(intent, PreparedRunIntent):
            raise ExecutionReceiptError("intent is invalid")
        if not isinstance(plan, CustomDispatchPlan):
            raise ExecutionReceiptError("custom dispatch plan is invalid")
        current = self.authorization_store.read(authorization.authorization_id)
        if authorization.payload_digest != current.payload_digest:
            raise ExecutionReceiptError("authorization changed since review")
        _check_intent(current, intent, plan)
        if current.status == "dispatch_reserved":
            return self._replay_reserved(
                current, intent=intent, plan=plan, owner_id=owner_id, lease_epoch=lease_epoch, attempt_id=attempt_id,
                reservation_id=reservation_id, executor_key=executor_idempotency_key, reservation_key=reservation_idempotency_key,
            )
        if type(lease_epoch) is not int or lease_epoch != 1:
            raise ExecutionReceiptError("new reservations require the initial lease epoch")
        if current.status != "issued":
            raise ExecutionReceiptError(f"authorization is not claimable in status {current.status}")
        try:
            claimed = self.authorization_store.claim(
                authorization.authorization_id,
                idempotency_key=authorization.idempotency_key,
                current_binding_ref=intent.binding_ref,
                current_freshness_cursor_ref=authorization.freshness_cursor_ref,
                owner_id=owner_id,
                lease_seconds=lease_seconds, require_issued=True,
            )
            self._emit_trace(
                "option.authorization.changed",
                {
                    "authorization_ref": claimed.payload_digest,
                    "from_status": "issued",
                    "to_status": "claimed",
                    "receipt_ref": claimed.receipt_digest,
                },
            )
        except ExecutionAuthorizationError as error:
            raise ExecutionReceiptError(str(error)) from error
        try:
            reservation = DispatchReservation.reserve(
                control_store=self.control_store,
                intent=intent,
                authorization_id=claimed.authorization_id,
                authorization_payload_digest=claimed.payload_digest,
                authorization_validity_revision=authorization_validity_revision,
                attempt_id=attempt_id,
                lease_epoch=lease_epoch,
                executor_idempotency_key=executor_idempotency_key,
                record_id=reservation_id,
                idempotency_key=reservation_idempotency_key,
                expectations=expectations,
                now=now,
            )
        except Exception as error:
            try:
                self.authorization_store.transition(
                    claimed.authorization_id,
                    transition_id=_identifier(f"invalidate-{claimed.authorization_id}", "transition_id"),
                    idempotency_key=claimed.idempotency_key,
                    expected_status="claimed",
                    target_status="invalidated",
                    owner_id=claimed.claim_owner_id or owner_id,
                    lease_epoch=claimed.lease_epoch or lease_epoch,
                    prior_receipt_digest=claimed.receipt_digest,
                    metadata={"reason": "dispatch_reservation_rejected"},
                )
            except Exception as transition_error:
                raise ExecutionReceiptError(
                    "dispatch reservation failed and authorization invalidation could not be recorded: "
                    + str(transition_error)
                ) from transition_error
            raise ExecutionReceiptError("dispatch reservation rejected") from error
        try:
            reserved = self.authorization_store.transition(
                claimed.authorization_id,
                transition_id=_identifier(f"reserved-{reservation.reservation_id}", "transition_id"),
                idempotency_key=claimed.idempotency_key,
                expected_status="claimed",
                target_status="dispatch_reserved",
                owner_id=claimed.claim_owner_id or owner_id,
                lease_epoch=claimed.lease_epoch or lease_epoch,
                prior_receipt_digest=claimed.receipt_digest,
                metadata={"reason": "dispatch_reservation_created", "reservation_id": reservation.reservation_id,
                          "attempt_id": attempt_id, "intent_digest": intent.content_digest, "plan_digest": plan.content_digest},
            )
            attempt = self.supervisor_store.create(reservation)
            self._emit_trace(
                "option.authorization.changed",
                {
                    "authorization_ref": reserved.payload_digest,
                    "from_status": "claimed",
                    "to_status": "dispatch_reserved",
                    "receipt_ref": reserved.receipt_digest,
                },
            )
            self._emit_trace(
                "option.dispatch.reserved",
                {
                    "authorization_ref": reserved.payload_digest,
                    "reservation_ref": reservation.content_digest,
                    "control_sequence": reservation.control_sequence,
                },
            )
        except Exception as error:
            raise ExecutionReceiptError(
                "dispatch reservation exists but its durable attempt could not be recorded"
            ) from error
        return CapabilityDispatchReceipt(
            authorization_id=reserved.authorization_id,
            authorization_payload_digest=reserved.payload_digest,
            intent_digest=intent.content_digest,
            reservation_id=reservation.reservation_id,
            attempt_id=attempt.attempt_id,
            lease_epoch=attempt.lease_epoch,
            status="dispatch_reserved",
            plan_digest=plan.content_digest,
        )

    def _request_spawn(self, receipt, owner_id):
        return self.supervisor_store.transition(
            receipt.attempt_id, expected_status="reserved", target_status="spawn_requested",
            transition_id=_identifier(f"spawn-request-{receipt.attempt_id}", "transition_id"),
            owner_id=owner_id, lease_epoch=receipt.lease_epoch, reason="trusted executor requested spawn",
        )

    def acknowledge_executor(
        self,
        receipt: CapabilityDispatchReceipt,
        *,
        owner_id: str,
        process_handle_ref: str,
    ) -> CapabilityDispatchReceipt:
        """Record a trusted B1 executor handle; never create one here."""
        current, requested = self._assert_receipt_binding(receipt)
        if current.status != "dispatch_reserved" or current.claim_owner_id != owner_id:
            raise ExecutionReceiptError("executor acknowledgement requires the current dispatch lease")
        if requested.status == "reserved":
            with self.authorization_store.spawn_permit(current, owner_id):
                requested = self._request_spawn(receipt, owner_id)
        acknowledged = self.supervisor_store.transition(
            requested.attempt_id,
            target_status="spawn_acknowledged",
            transition_id=_identifier(f"spawn-ack-{receipt.attempt_id}", "transition_id"),
            owner_id=owner_id,
            lease_epoch=requested.lease_epoch,
            process_handle_ref=process_handle_ref,
            reason="trusted executor acknowledged handle",
        )
        running = self.supervisor_store.transition(
            acknowledged.attempt_id,
            target_status="running",
            transition_id=_identifier(f"running-{receipt.attempt_id}", "transition_id"),
            owner_id=owner_id,
            lease_epoch=acknowledged.lease_epoch,
            process_handle_ref=process_handle_ref,
            reason="trusted executor is running",
        )
        self.authorization_store.transition(
            receipt.authorization_id,
            transition_id=_identifier(f"running-{receipt.authorization_id}", "transition_id"),
            idempotency_key=current.idempotency_key, expected_status="dispatch_reserved", target_status="running",
            owner_id=owner_id, lease_epoch=receipt.lease_epoch, prior_receipt_digest=current.receipt_digest,
            metadata={"reason": "trusted_executor_acknowledged", "attempt_id": receipt.attempt_id},
        )
        return _advance(receipt, lease_epoch=running.lease_epoch, status='running')

    def spawn_and_acknowledge(
        self,
        *,
        receipt: CapabilityDispatchReceipt,
        owner_id: str,
        executor: Any,
        request: Any,
        policy: Any,
        canary: Any,
    ) -> CapabilityDispatchReceipt:
        """Consume one reserved attempt through a trusted executor handle.

        The executor owns process creation and returns a handle identity.  A
        receipt is advanced to ``running`` only after that handle is durably
        recorded.  Any spawn/ack uncertainty is isolated as
        ``dispatch_unknown``; this method never retries by creating another
        process.
        """

        from ..native_containment.contracts import ContainmentRequest
        from ..native_containment.host import CanaryResult
        from ..native_containment.policy import ContainmentPolicy

        authorization, attempt = self._assert_receipt_binding(receipt)
        if receipt.status != "dispatch_reserved":
            raise ExecutionReceiptError("spawn_and_acknowledge requires a dispatch_reserved receipt")
        if not isinstance(request, ContainmentRequest):
            raise ExecutionReceiptError("containment request is invalid")
        if not isinstance(policy, ContainmentPolicy):
            raise ExecutionReceiptError("containment policy is invalid")
        if not isinstance(canary, CanaryResult):
            raise ExecutionReceiptError("containment canary is invalid")
        spawn = getattr(executor, "spawn", None)
        terminate = getattr(executor, "terminate", None)
        if not callable(spawn) or not callable(terminate):
            raise ExecutionReceiptError("trusted executor lacks spawn/terminate lifecycle")
        from .custom_dispatcher import require_containment_request

        if canary.status != "supported" or any(not assertion.passed for assertion in canary.assertions):
            raise ExecutionReceiptError("executor needs a supported containment assessment")
        require_containment_request(request, policy, attempt_id=attempt.attempt_id,
                                    intent_digest=attempt.intent_digest, bundle_ref=authorization.bundle_ref)
        requested = spawned = None
        try:
            with self.authorization_store.spawn_permit(authorization, owner_id):
                requested = self._request_spawn(receipt, owner_id)
                spawned = spawn(request, policy, canary)
            return self.acknowledge_executor(
                receipt, owner_id=owner_id,
                process_handle_ref=_identifier(getattr(spawned, "handle_ref"), "process_handle_ref"),
            )
        except Exception:
            if requested is None:
                raise
            if spawned is not None:
                try:
                    terminate(spawned)
                except Exception:
                    pass
            self._mark_dispatch_unknown(
                authorization, requested, reason="trusted executor spawn or acknowledgement was uncertain",
            )
            return _advance(receipt, lease_epoch=receipt.lease_epoch, status="dispatch_unknown")

    def take_over_lease(
        self,
        receipt: CapabilityDispatchReceipt,
        *,
        owner_id: str,
        transition_id: str,
        lease_seconds: int,
        reason: str,
    ) -> CapabilityDispatchReceipt:
        """Fence an expired worker across authorization and supervisor journals.

        The two durable journals cannot be committed as one filesystem write.
        Recovery therefore advances authorization first, then requires the
        supervisor to reach the exact same newer epoch.  A crash between those
        writes is fail-closed: the old worker is fenced and a retry replays the
        same takeover transition instead of creating a second attempt.
        """

        _authorization, attempt = self._assert_receipt_binding(
            receipt,
            allow_prior_lease_epoch=True,
        )
        transition = _identifier(transition_id, "transition_id")
        authorization = self.authorization_store.read(receipt.authorization_id)
        if authorization.status not in {"dispatch_reserved", "running"}:
            raise ExecutionReceiptError(
                f"authorization cannot be recovered from status {authorization.status}"
            )
        if attempt.authorization_id != authorization.authorization_id:
            raise ExecutionReceiptError("supervisor attempt is bound to another authorization")
        owner = _identifier(owner_id, "owner_id")
        if authorization.lease_epoch is None:
            raise ExecutionReceiptError("authorization lease epoch is missing")

        receipt_epoch = receipt.lease_epoch
        authorization_epoch = authorization.lease_epoch
        attempt_epoch = attempt.lease_epoch
        if authorization_epoch == attempt_epoch == receipt_epoch:
            recovery_mode = "advance_both"
        elif authorization_epoch == receipt_epoch + 1 and attempt_epoch == receipt_epoch:
            if authorization.claim_owner_id != owner:
                raise ExecutionReceiptError(
                    "authorization takeover is owned by another recovery supervisor"
                )
            recovery_mode = "repair_supervisor"
        elif authorization_epoch == attempt_epoch == receipt_epoch + 1:
            if authorization.claim_owner_id != owner or attempt.lease_owner_id != owner:
                raise ExecutionReceiptError(
                    "completed lease takeover is owned by another recovery supervisor"
                )
            return CapabilityDispatchReceipt(
                authorization_id=authorization.authorization_id,
                authorization_payload_digest=authorization.payload_digest,
                intent_digest=receipt.intent_digest,
                reservation_id=receipt.reservation_id,
                attempt_id=attempt.attempt_id,
                lease_epoch=attempt.lease_epoch,
                status=authorization.status,
                plan_digest=receipt.plan_digest,
            )
        else:
            self._mark_dispatch_unknown(
                authorization,
                attempt,
                reason="authorization and supervisor lease epochs cannot be reconciled",
            )
            raise ExecutionReceiptError(
                "authorization and supervisor lease epochs are irreconcilable; dispatch_unknown recorded"
            )
        try:
            if recovery_mode == "advance_both":
                recovered_authorization = self.authorization_store.take_over_lease(
                    authorization.authorization_id,
                    owner_id=owner,
                    transition_id=transition,
                    lease_seconds=lease_seconds,
                    reason=reason,
                )
            else:
                recovered_authorization = authorization
            if recovered_authorization.lease_epoch != receipt_epoch + 1 or recovered_authorization.claim_owner_id != owner:
                raise ExecutionReceiptError("lease takeover did not return the requested epoch and owner")
            recovered_attempt = self.supervisor_store.take_over_lease(
                attempt.attempt_id,
                owner_id=owner,
                transition_id=_identifier(f"{transition}.supervisor", "transition_id"),
                reason=reason,
            )
        except Exception as error:
            raise ExecutionReceiptError("lease takeover could not be durably reconciled") from error
        if recovered_attempt.lease_epoch != recovered_authorization.lease_epoch:
            raise ExecutionReceiptError("lease takeover produced divergent authorization and supervisor epochs")
        return CapabilityDispatchReceipt(
            authorization_id=recovered_authorization.authorization_id,
            authorization_payload_digest=recovered_authorization.payload_digest,
            intent_digest=receipt.intent_digest,
            reservation_id=receipt.reservation_id,
            attempt_id=recovered_attempt.attempt_id,
            lease_epoch=recovered_attempt.lease_epoch,
            status=recovered_authorization.status,
            plan_digest=receipt.plan_digest,
        )

    def _mark_dispatch_unknown(self, authorization: Any, attempt: Any, *, reason: str) -> None:
        """Fence both journals when their epochs cannot be reconciled safely."""

        supervisor_statuses = {"reserved", "spawn_requested", "spawn_acknowledged", "running"}
        authorization_statuses = {"claimed", "dispatch_reserved", "running"}
        if attempt.status not in supervisor_statuses:
            raise ExecutionReceiptError(
                "irreconcilable supervisor state cannot be isolated as dispatch_unknown"
            )
        if authorization.status not in authorization_statuses:
            raise ExecutionReceiptError(
                "irreconcilable authorization state cannot be isolated as dispatch_unknown"
            )
        supervisor_owner = attempt.lease_owner_id or authorization.claim_owner_id
        authorization_owner = authorization.claim_owner_id or attempt.lease_owner_id
        if supervisor_owner is None or authorization_owner is None:
            raise ExecutionReceiptError("dispatch_unknown isolation requires durable lease owners")
        try:
            self.supervisor_store.transition(
                attempt.attempt_id,
                target_status="dispatch_unknown",
                transition_id=_identifier(f"dispatch-unknown-{attempt.attempt_id}", "transition_id"),
                owner_id=supervisor_owner,
                lease_epoch=attempt.lease_epoch,
                reason=reason,
                process_handle_ref=attempt.process_handle_ref,
            )
            self.authorization_store.transition(
                authorization.authorization_id,
                transition_id=_identifier(
                    f"dispatch-unknown-{authorization.authorization_id}", "transition_id"
                ),
                idempotency_key=authorization.idempotency_key,
                expected_status=authorization.status,
                target_status="dispatch_unknown",
                owner_id=authorization_owner,
                lease_epoch=authorization.lease_epoch,
                prior_receipt_digest=authorization.receipt_digest,
                metadata={"reason": reason, "attempt_id": attempt.attempt_id},
            )
        except Exception as error:
            raise ExecutionReceiptError("dispatch_unknown isolation could not be durably recorded") from error

    def isolate_dispatch_unknown(
        self,
        receipt: CapabilityDispatchReceipt,
        *,
        reason: str,
    ) -> CapabilityDispatchReceipt:
        """Fence one running dispatch after a post-spawn handoff failure.

        This is intentionally not a retry or a terminal success path.  It is
        the only public escape hatch for a trusted gateway that has lost
        certainty after the unique reservation crossed the spawn boundary.
        The journals are fenced together, and the returned receipt cannot be
        used to start another process.
        """

        authorization, attempt = self._assert_receipt_binding(receipt)
        if receipt.status != "running":
            raise ExecutionReceiptError(
                "dispatch_unknown isolation requires a running receipt"
            )
        self._mark_dispatch_unknown(
            authorization,
            attempt,
            reason=_text(reason, "reason", maximum=256),
        )
        return _advance(receipt, lease_epoch=receipt.lease_epoch, status='dispatch_unknown')

    def reconcile(
        self,
        receipt: CapabilityDispatchReceipt,
        *,
        owner_id: str,
        artifact_validation: ArtifactContractValidationV11,
        object_graph_ref: str,
        termination_proof: Any | None = None,
        terminal_reconciliation: TerminalSideEffectReconciliation | None = None,
    ) -> CapabilityDispatchReceipt:
        """Close one running attempt only after the v1.1 aggregate gate.

        The method records no model payload and has no process-control power.
        A trusted executor supplies the artifact validation aggregate and graph
        reference; this coordinator only verifies their attempt identity and
        advances the already-authorized journals exactly once.
        """

        _authorization, attempt = self._assert_receipt_binding(receipt)
        if not isinstance(artifact_validation, ArtifactContractValidationV11):
            raise ExecutionReceiptError("artifact validation aggregate is invalid")
        _digest(object_graph_ref, "object_graph_ref")
        if artifact_validation.consumer_projection_ref != _authorization.consumer_projection_ref:
            raise ExecutionReceiptError("artifact validation is bound to another consumer projection")
        if artifact_validation.run_attempt_ref != attempt.content_digest:
            raise ExecutionReceiptError("artifact validation is bound to another attempt state")
        authorization = self.authorization_store.read(receipt.authorization_id)

        if attempt.status in {"spawn_acknowledged", "running"}:
            try:
                self.supervisor_store.record_termination_proof(termination_proof)
            except Exception as error:
                raise ExecutionReceiptError(str(error)) from error
            if not isinstance(terminal_reconciliation, TerminalSideEffectReconciliation):
                raise ExecutionReceiptError("terminal side-effect reconciliation proof is required")
            terminal_reconciliation.assert_matches(
                attempt_ref=attempt.content_digest,
                authorization_id=authorization.authorization_id,
                lease_epoch=attempt.lease_epoch,
                artifact_aggregate_ref=artifact_validation.aggregate_ref,
                object_graph_ref=object_graph_ref,
            )

        if artifact_validation.validation_status == FAILED:
            if attempt.status in {"spawn_acknowledged", "running"}:
                attempt = self.supervisor_store.transition(
                    attempt.attempt_id,
                    target_status="failed",
                    transition_id=_identifier(f"failed-{attempt.attempt_id}", "transition_id"),
                    owner_id=owner_id,
                    lease_epoch=attempt.lease_epoch,
                    reason="artifact_contract_failed",
                    process_handle_ref=attempt.process_handle_ref,
                )
            if authorization.status == "running":
                authorization = self.authorization_store.transition(
                    authorization.authorization_id,
                    transition_id=_identifier(
                        f"failed-{authorization.authorization_id}", "transition_id"
                    ),
                    idempotency_key=authorization.idempotency_key,
                    expected_status="running",
                    target_status="failed",
                    owner_id=authorization.claim_owner_id or owner_id,
                    lease_epoch=authorization.lease_epoch or receipt.lease_epoch,
                    prior_receipt_digest=authorization.receipt_digest,
                    metadata={"reason": "artifact_contract_failed", "attempt_id": receipt.attempt_id},
                )
            elif authorization.status != "failed":
                raise ExecutionReceiptError(
                    f"authorization cannot reconcile from status {authorization.status}"
                )
            self._emit_trace(
                "option.authorization.changed",
                {
                    "authorization_ref": authorization.payload_digest,
                    "from_status": "running",
                    "to_status": "failed",
                    "receipt_ref": authorization.receipt_digest,
                },
            )
            self._emit_trace(
                "option.execution.reconciled",
                {
                    "authorization_ref": authorization.payload_digest,
                    "lease_epoch": attempt.lease_epoch,
                    "outcome": "failed",
                    "object_graph_ref": _digest(object_graph_ref, "object_graph_ref"),
                },
            )
            return _advance(receipt, lease_epoch=attempt.lease_epoch, status='failed')

        if artifact_validation.validation_status not in {PASSED, PASSED_WITH_WARNINGS}:
            raise ExecutionReceiptError("artifact validation did not reach a terminal pass")
        if attempt.status in {"spawn_acknowledged", "running"}:
            attempt = self.supervisor_store.transition(
                attempt.attempt_id,
                target_status="terminated",
                transition_id=_identifier(f"terminated-{attempt.attempt_id}", "transition_id"),
                owner_id=owner_id,
                lease_epoch=attempt.lease_epoch,
                reason="artifact_contract_reconciled",
                process_handle_ref=attempt.process_handle_ref,
            )
        if attempt.status == "terminated":
            attempt = self.supervisor_store.transition(
                attempt.attempt_id,
                target_status="consumed",
                transition_id=_identifier(f"consumed-{attempt.attempt_id}", "transition_id"),
                owner_id=owner_id,
                lease_epoch=attempt.lease_epoch,
                reason="artifact_contract_reconciled",
                process_handle_ref=attempt.process_handle_ref,
            )
        if authorization.status == "running":
            authorization = self.authorization_store.transition(
                authorization.authorization_id,
                transition_id=_identifier(
                    f"consumed-{authorization.authorization_id}", "transition_id"
                ),
                idempotency_key=authorization.idempotency_key,
                expected_status="running",
                target_status="consumed",
                owner_id=authorization.claim_owner_id or owner_id,
                lease_epoch=authorization.lease_epoch or receipt.lease_epoch,
                prior_receipt_digest=authorization.receipt_digest,
                metadata={"reason": "artifact_contract_reconciled", "attempt_id": receipt.attempt_id},
            )
        elif authorization.status != "consumed":
            raise ExecutionReceiptError(
                f"authorization cannot reconcile from status {authorization.status}"
            )
        self._emit_trace(
            "option.authorization.changed",
            {
                "authorization_ref": authorization.payload_digest,
                "from_status": "running",
                "to_status": "consumed",
                "receipt_ref": authorization.receipt_digest,
            },
        )
        self._emit_trace(
            "option.execution.reconciled",
            {
                "authorization_ref": authorization.payload_digest,
                "lease_epoch": attempt.lease_epoch,
                "outcome": "consumed",
                "object_graph_ref": _digest(object_graph_ref, "object_graph_ref"),
            },
        )
        return _advance(receipt, lease_epoch=attempt.lease_epoch, status='consumed')

    def _replay_reserved(self, authorization, *, intent, plan, owner_id, lease_epoch, attempt_id, reservation_id,
                         executor_key, reservation_key) -> CapabilityDispatchReceipt:
        from .dispatch import DispatchReservation

        candidates = [
            record
            for record in self.control_store.records()
            if record.request.record_type == "dispatch_reservation"
            and record.request.value.get("authorization_id") == authorization.authorization_id
            and record.request.value.get("intent_digest") == intent.content_digest
        ]
        if len(candidates) != 1:
            raise ExecutionReceiptError("dispatch_reserved authorization requires one matching reservation")
        reservation = DispatchReservation.from_control_record(
            intent=intent,
            control_record=candidates[-1],
        )
        if (reservation.authorization_payload_digest != authorization.payload_digest
                or authorization.claim_owner_id != owner_id or type(lease_epoch) is not int
                or authorization.lease_epoch != lease_epoch or reservation.attempt_id != attempt_id
                or reservation.reservation_id != reservation_id or reservation.executor_idempotency_key != executor_key
                or candidates[0].request.idempotency_key != reservation_key):
            raise ExecutionReceiptError("retry is bound to another reservation or lease")
        history = self.authorization_store.history(authorization.authorization_id)
        receipt = CapabilityDispatchReceipt(
            authorization_id=authorization.authorization_id,
            authorization_payload_digest=authorization.payload_digest,
            intent_digest=intent.content_digest,
            reservation_id=reservation.reservation_id,
            attempt_id=reservation.attempt_id,
            lease_epoch=authorization.lease_epoch,
            status=authorization.status,
            plan_digest=plan.content_digest,
        )
        _require_plan(history, receipt)
        attempt = self.supervisor_store.create(reservation)
        if attempt.status != "reserved" or attempt.lease_epoch != receipt.lease_epoch:
            raise ExecutionReceiptError("the reserved attempt already started or needs recovery")
        return receipt


__all__ = [
    "ARTIFACT_CONTRACT_V11",
    "ARTIFACT_CONTRACT_V11_PROFILE",
    "ArtifactContractValidationV11",
    "CapabilityDispatchCoordinator",
    "CapabilityDispatchReceipt",
    "ExecutionReceiptError",
    "TERMINAL_RECONCILIATION_CONTRACT_VERSION",
    "TerminalSideEffectReconciliation",
    "derive_stable_side_effect_ref",
    "validate_artifact_contract_v11",
]
