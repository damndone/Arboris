"""Core checkpoints and original receipts; never resubmit an unknown effect.

The session log owns content; TurnStore holds compact references and usage.
Local execution ownership is held for the entire command, including tools.
Recovery is explicit per project: this module does not discover project roots
or initiate provider calls from an application import.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import asdict
from uuid import uuid4

from . import tool_receipts, turn_clock
from ..repository.session_log import EntryRef, SessionAppendPendingError, session_payload_digest
from .turn_store import TERMINAL, TurnStoreError


class TurnRecoveryRequired(TurnStoreError):
    """Recovery lacks evidence; operator reconciliation is required."""


class TurnRuntimeChanged(TurnRecoveryRequired):
    """The model, its settings, the tools or compaction differ from the checkpoint; the original runtime can resume it."""


class TurnEffectUnknown(TurnRecoveryRequired):
    """A tool call may have taken effect without a durable receipt; the turn is neither replayed nor discarded."""


class TurnStepUnverified(TurnRecoveryRequired):
    """A phase stopped mid-consumption without a replay-safe receipt; it is never replayed, but the turn can end."""


_STATE_FIELDS = (
    "_steps_used", "_overflow_retried",
    "_last_tool_call_fingerprint", "_consecutive_identical_tool_calls",
    "_answered_tool_calls", "_tools_used", "_last_tool_failure", "_ready_proposal",
    "_ready_recheck",
)

_RETRY_FIELDS = ("_argument_corrected", "_idle_steps", "_replays_in_a_row", "_refused_tool_calls")


def _retry_state(core):
    values = {name: getattr(core, name) for name in _RETRY_FIELDS}
    if any(values.values()) or core._seen_evidence:
        return {"retry_state": dict(values, _seen_evidence=sorted(core._seen_evidence))}
    return {}


def _checked_retry_state(state):
    if "retry_state" not in state:
        return {}
    values = state["retry_state"]
    if (not isinstance(values, dict) or set(values) != {*_RETRY_FIELDS, "_seen_evidence"}
            or type(values["_argument_corrected"]) is not bool
            or not isinstance(values["_refused_tool_calls"], dict)
            or any(type(n) is not int or n < 0 for n in (
                values["_idle_steps"], values["_replays_in_a_row"], *values["_refused_tool_calls"].values()))
            or not isinstance(values["_seen_evidence"], list)
            or not all(isinstance(item, str) for item in values["_seen_evidence"])):
        raise TurnRecoveryRequired("invalid retry state in the Core checkpoint")
    return dict(values, _seen_evidence=set(values["_seen_evidence"]))


def invocation_id(session_id, command_id, step, call_id):
    return "invocation_" + hashlib.sha256(json.dumps([
        "workbench.agent.invocation.v1", session_id, command_id, step, call_id,
    ], separators=(",", ":")).encode()).hexdigest()


def _contract_fields(core):
    discovery = {}
    if getattr(core, "progressive", False):
        from .progressive import PROFILE

        discovery["discovery"] = PROFILE

    catalog = getattr(core, "tool_catalog", None)
    tools = core.tools if catalog is None else catalog.checkpoint_fields()
    return {"model": core.model_name, "model_config": core.model_config_identity, **discovery, "tools": tools,
            "compaction": core.compaction_policy.to_dict() if core.compaction_policy else None}


def _runtime_contract(core):
    return json.loads(json.dumps(_contract_fields(core), ensure_ascii=False, allow_nan=False))


def _runtime_contract_sha256(core):
    fields = _contract_fields(core)
    try:
        encoded = json.dumps(fields, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    except TypeError:
        encoded = json.dumps(_runtime_contract(core), ensure_ascii=False, allow_nan=False,
                             sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _runtime_contract_unchanged(state, core):
    if "runtime_contract" in state:
        return state["runtime_contract"] == _runtime_contract(core)
    return state.get("runtime_contract_sha256") == _runtime_contract_sha256(core)


class TurnJournal:
    def __init__(self, store, repository, *, session_id, execution_mode="ask", report_intent=None):
        self.store, self.repository = store, repository
        self.session_id, self.execution_mode = session_id, execution_mode
        self.report_intent = report_intent
        self.record = None
        self.owner = "runtime_" + uuid4().hex
        self.started_at = None
        self._active_since = None  # monotonic instant at which wall_s_used was zero

    def ownership(self):
        return self.store.execution_guard(self.session_id)

    def _edit(self, method, **values):
        # External queue/cancel writes are legitimate; always reload their CAS.
        self.record = self.store.get(self.record.turn_id)
        if self.record.lease_owner == self.owner and self.store.lease_lapsed(self.record):
            # The wall clock ran while the machine slept; the turn's monotonic budget
            # did not (IV Auto, 2026-10-31: 22 min asleep in one request, then HTTP 409).
            self.record = self.store.renew(self.record.turn_id, expected_version=self.record.version,
                owner=self.owner, fence=self.record.lease_epoch, lease_seconds=self.record.budget["timeout_s"] + 60)
        self.record = method(self.record.turn_id, expected_version=self.record.version,
                             owner=self.owner, fence=self.record.lease_epoch, **values)
        return self.record

    def start(self, core, text, *, continuation):
        if core._budget.max_steps is None or core._budget.timeout_s is None:
            raise TurnStoreError("durable commands require finite step and wall budgets")
        command = core._active_command_id
        self.started_at = time.time()
        self._active_since = time.monotonic()
        turn_id = "turn_" + hashlib.sha256(json.dumps([self.session_id, command]).encode()).hexdigest()[:32]
        initial = self._payload(core, "initial", command_id=command, turn_id=turn_id,
                                text=text, continuation=continuation)
        entry = self.repository.append_once(self.session_id, "turn_input", {
            "command_id": command, "text": text, "continuation": continuation, "initial_checkpoint": initial,
            **({"report_intent": self.report_intent} if self.report_intent is not None else {}),
        }, key=command, stage="turn_input")
        self.record = self.store.create(self.session_id, entry.entry_id, command_id=command, turn_id=turn_id,
            execution_mode=self.execution_mode,
            budget={"max_steps": core._budget.max_steps, "timeout_s": core._budget.timeout_s})
        self.record = self.store.claim(self.record.turn_id, expected_version=self.record.version,
            owner=self.owner, lease_seconds=core._budget.timeout_s + 60)
        self.save(core, "initial", text=text, continuation=continuation)
        self._edit(self.store.transition, status="running")

    def _payload(self, core, stage, *, command_id, turn_id, **details):
        payload = {"schema_version": "agent.core_checkpoint.v1", "command_id": command_id,
                   "turn_id": turn_id, "stage": stage, "started_at": self.started_at,
                   "budget": asdict(core._budget), "user_text": getattr(core, "_user_text", None),
                   "runtime_contract_sha256": _runtime_contract_sha256(core),
                   "phase_active": core._core_phase is not None,
                   "phase_replay_safe": bool(getattr(core._core_phase, "replay_safe", False)),
                   "phase_checkpoint": core._core_phase.checkpoint() if core._core_phase else None,
                   "phase_messages": core._phase_messages,
                   "state": {name: getattr(core, name) for name in _STATE_FIELDS}, **_retry_state(core), **details}
        # Match the existing message JSON boundary (e.g. domain StrEnum values)
        # before the private WAL's strict JSON-only validation.
        return json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))

    def save(self, core, stage, **details):
        # turn_state entries are written only here, keyed by their command id.
        states = self.repository.count_on_branch(self.session_id, entry_type="turn_state", key=self.record.command_id)
        payload = self._payload(core, stage, command_id=self.record.command_id, turn_id=self.record.turn_id, **details)
        entry = self.repository.append_once(self.session_id, "turn_state", payload,
                                            key=self.record.command_id, stage=f"checkpoint:{states}")
        self._edit(self.store.checkpoint, steps_used=core._steps_used,
                   wall_s_used=max(self.record.wall_s_used, time.monotonic() - self._active_since),
                   checkpoint={"state_entry_id": entry.entry_id})
        return entry

    def append_user(self, core, text):
        current = self.store.get(self.record.turn_id)
        override = getattr(core, "_resume_input", None)
        queued = next((q for q in current.queue if (q["message_id"] == override["queue_id"] if override else not q["consumed"])
                       and self.repository.get_entry(EntryRef(self.session_id, q["entry_id"])).payload["text"] == text), None)
        stage = override["user_stage"] if override else "user:" + queued["message_id"] if queued else "initial_user"
        self.save(core, "input", text=text, user_stage=stage, queue_id=queued["message_id"] if queued else None,
                  queue_kind=queued["kind"] if queued else None)
        entry = self.repository.append_once(self.session_id, "message", {
            "role": "user", "content": text, "command_id": current.command_id,
        }, key=current.command_id, stage=stage)
        if queued and not queued["consumed"]:
            self._edit(self.store.consume_queue, message_id=queued["message_id"])
        core._resume_input = None
        return entry

    def enqueue(self, kind, text):
        message_id = "queue_" + uuid4().hex
        entry = self.repository.append_once(self.session_id, "turn_queue", {"text": text, "kind": kind},
                                            key=message_id, stage="queue_input")
        current = self.store.get(self.record.turn_id)
        self.record = self.store.enqueue(current.turn_id, kind, entry.entry_id,
                                        expected_version=current.version, message_id=message_id)

    def cancel(self):
        current = self.store.get(self.record.turn_id)
        self.record = self.store.request_cancel(current.turn_id, expected_version=current.version)

    def assistant(self, core, payload, *, request_id, context_fingerprint):
        self.save(core, "assistant", assistant=payload, request_id=request_id,
                  context_fingerprint=context_fingerprint)
        return self.assistant_message(payload, core._steps_used)

    def assistant_message(self, payload, step):
        return self.repository.append_once(self.session_id, "analysis_candidate" if payload.get("review_pending") else "message", payload,
            key=self.record.command_id, stage=f"assistant:{step}")

    def identity(self, core, call):
        call_id = str(call.get("tool_call_id", ""))
        return dict(session_id=self.session_id, command_id=self.record.command_id,
                    provider_step=core._steps_used, tool_call_id=call_id,
                    invocation_id=invocation_id(self.session_id, self.record.command_id, core._steps_used, call_id),
                    tool_call=call)

    def original_receipt(self, core, call):
        identity = self.identity(core, call)
        entry = tool_receipts.read(self.repository, **identity)
        current = self.store.get(self.record.turn_id)
        if entry is None and identity["invocation_id"] in current.tool_calls:
            raise TurnEffectUnknown("tool has no durable original receipt; do not reexecute")
        return entry.payload["tool_result"] if entry is not None else None

    def before_tool(self, core, call):
        identity = self.identity(core, call)
        entry = self.repository.append_once(self.session_id, "tool_intent", identity,
            key=identity["invocation_id"], stage="tool_intent")
        self._edit(self.store.record_tool_call, tool_call_id=identity["invocation_id"],
                   operation_key=identity["invocation_id"], checkpoint={"intent_entry_id": entry.entry_id})

    def result_message(self, core, call, payload):
        identity = self.identity(core, call)
        payload = json.loads(json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False))
        receipt = tool_receipts.persist(self.repository, **identity, payload=payload)
        message = tool_receipts.repair_message(self.repository, **identity)
        current = self.store.get(self.record.turn_id)
        pending = current.tool_calls.get(identity["invocation_id"])
        if pending and pending["status"] == "pending":
            self._edit(self.store.resolve_tool_call, tool_call_id=identity["invocation_id"],
                       operation_key=identity["invocation_id"], evidence={"receipt_entry_id": receipt.entry_id})
        if core._core_phase is not None:
            self.save(core, "phase_ready")
        return message

    def finish(self, core):
        self.save(core, "terminal", final_status=core._final_status,
                  response=getattr(core, "_durable_response", ""))
        self._edit(self.store.transition, status="failed" if core._final_status == "blocked"
                   else core._final_status or "completed")
        from .desktop_notifications import schedule_notification
        schedule_notification(self.repository, self.record)

    def interrupted(self, core):
        # Do not replace the pre-assistant checkpoint with half-applied state.
        current = self.store.get(self.record.turn_id)
        if current.status == "running":
            self._edit(self.store.transition, status="interrupted")
        core._final_status = "interrupted"

    def end_unfinished(self, core, turn_id, guard):
        """End this session's unfinished turn as failed, at the person's request; nothing is rerun.

        Refused while a tool call may have taken effect without a durable receipt. A phase
        stopped mid-consumption is never replayed; its reply says the step may have saved results.
        """
        current = self.store.get(turn_id)
        if current.session_id != self.session_id or current.status not in {"running", "interrupted"}:
            raise TurnRecoveryRequired("only this conversation's running or interrupted turn can be ended")
        if current.status == "running":
            current = self.store.interrupt_orphaned(turn_id, expected_version=current.version, guard=guard)
        if any(call["status"] == "pending" for call in current.tool_calls.values()):
            raise TurnEffectUnknown("tool has no durable original receipt; do not discard")
        states = [entry.payload for entry in self.repository.turn_entries(self.session_id, current.command_id)
                  if entry.entry_type == "turn_state"]
        mid_step = bool(states) and states[-1].get("stage") == "phase_consuming" and states[-1].get("phase_replay_safe") is not True
        error = "turn_ended_mid_step" if mid_step else "turn_ended"
        if current.lease_owner != self.owner:
            current = self.store.claim(turn_id, expected_version=current.version, owner=self.owner, lease_seconds=60)
        self.record = current
        core._user_text = core._last_person_text()
        core._persist_terminal_error(error)
        reply = next(entry for entry in reversed(self.repository.get_branch(
                         self.session_id, payload_entry_types=frozenset({"message"})))
                     if entry.entry_type == "message" and entry.payload.get("command_id") == current.command_id
                     and entry.payload.get("error") == error)
        if self.record.requires_reconcile:
            self._edit(self.store.mark_reconciled, evidence={"ended_reply_entry_id": reply.entry_id})
        self._edit(self.store.transition, status="failed")
        return reply.payload

    def recover(self, core, turn_id, guard):
        self.record = self.store.get(turn_id)
        if self.record.session_id != self.session_id or self.record.status in TERMINAL:
            raise TurnRecoveryRequired("turn is terminal or belongs to another session")
        try:
            self.repository.recover_append_once(self.session_id)
        except SessionAppendPendingError:
            # A compact append intent without a logged message can only be
            # completed from the exact prior input checkpoint. Other unknown
            # content still fails the repository's stage/digest checks.
            inputs = [entry for entry in self.repository.turn_entries(self.session_id, self.record.command_id)
                      if entry.entry_type == "turn_state"]
            if not inputs or inputs[-1].payload.get("stage") != "input":
                raise
            if (inputs[-1].idempotency is None
                    or inputs[-1].idempotency["payload_sha256"] != session_payload_digest("turn_state", inputs[-1].payload)):
                raise TurnRecoveryRequired("input checkpoint digest is invalid")
            pending_input = inputs[-1].payload
            self.repository.append_once(self.session_id, "message", {"role": "user", "content": pending_input["text"],
                "command_id": pending_input["command_id"]}, key=pending_input["command_id"], stage=pending_input["user_stage"])
        if self.record.status == "running":
            self.record = self.store.interrupt_orphaned(turn_id, expected_version=self.record.version, guard=guard)
        elif self.record.lease_owner is not None:
            self.record = self.store.release_orphaned_claim(turn_id, expected_version=self.record.version, guard=guard)
        pending_ids = {call["checkpoint"]["intent_entry_id"] for call in self.record.tool_calls.values()
                       if call["status"] == "pending"}
        required = pending_ids or ({self.record.input_entry_id} if not self.record.steps_used else set())
        branch = self.repository.turn_entries(self.session_id, self.record.command_id, required=required)
        states = [e for e in branch if e.entry_type == "turn_state"]
        closed = any(e.entry_type == "custom_message" for e in branch)
        selected = {e.entry_id: e for e in branch if e.entry_type in {"turn_input", "tool_intent"}}
        if not states:
            entry = selected.get(self.record.input_entry_id)
            if (entry is None or entry.entry_type != "turn_input"
                    or entry.idempotency != {"key": self.record.command_id, "stage": "turn_input",
                                             "payload_sha256": session_payload_digest(entry.entry_type, entry.payload)}
                    or self.record.steps_used or self.record.tool_calls):
                raise TurnRecoveryRequired("turn has no durable Core checkpoint")
            state = entry.payload["initial_checkpoint"]
            state_entry_id = entry.entry_id
        else:
            state = states[-1].payload
            state_entry_id = states[-1].entry_id
        for index, entry in enumerate(states):
            if (entry.session_id != self.session_id or entry.payload.get("turn_id") != turn_id
                    or entry.payload.get("command_id") != self.record.command_id
                    or entry.idempotency != {"key": self.record.command_id, "stage": f"checkpoint:{index}",
                                             "payload_sha256": session_payload_digest(entry.entry_type, entry.payload)}):
                raise TurnRecoveryRequired("Core checkpoint identity or content digest is invalid")
        if state.get("schema_version") != "agent.core_checkpoint.v1":
            raise TurnRecoveryRequired("unsupported Core checkpoint schema")
        if (state.get("stage") not in {"initial", "input", "provider", "assistant", "repair", "ready", "terminal",
                                      "phase_ready", "phase_received", "phase_consuming", "phase_applied"}
                or state.get("command_id") != self.record.command_id or state.get("turn_id") != turn_id
                or set(state.get("state", {})) != set(_STATE_FIELDS)
                or {key: state["budget"][key] for key in ("max_steps", "timeout_s")} != self.record.budget
                or state["state"]["_steps_used"] < self.record.steps_used):
            raise TurnRecoveryRequired("Core checkpoint runtime contract or cumulative budget changed")
        if not _runtime_contract_unchanged(state, core):
            raise TurnRuntimeChanged("Core checkpoint runtime contract changed")
        retry_state = _checked_retry_state(state)
        if state["stage"] == "phase_consuming":
            if state.get("phase_replay_safe") is not True or core.phase_restorer is None:
                raise TurnStepUnverified("phase has no durable original transition receipt; do not reexecute")
            restored = core.phase_restorer(state["phase_checkpoint"])
            if not getattr(restored, "replay_safe", False):
                raise TurnStepUnverified("phase has no durable original transition receipt; do not reexecute")
            received = next((entry.payload for entry in reversed(states[:-1])
                if entry.payload["stage"] == "phase_received"
                and entry.payload["phase_checkpoint"]["episode_id"] == state["phase_checkpoint"]["episode_id"]), None)
            if received is None:
                raise TurnRecoveryRequired("pure phase has no durable original provider events")
            state = {**state, "stage":"phase_received", "phase_events":received["phase_events"],
                     "phase_error":received["phase_error"]}
        if state.get("phase_active"):
            applied = state.get("phase_step")
            if not (applied and applied["next"] in {"completed", "refused"}):
                if core.phase_restorer is None or state.get("phase_checkpoint") is None:
                    raise TurnRecoveryRequired("phase checkpoint requires a registered phase restorer")
                core._core_phase = core.phase_restorer(state["phase_checkpoint"])
                core._phase_messages = list(state["phase_messages"])
        self.started_at = state["started_at"]
        receipts = []
        for call_key, call in self.record.tool_calls.items():
            if call["status"] != "pending":
                continue
            intent = selected.get(call["checkpoint"]["intent_entry_id"])
            if (intent is None or intent.entry_type != "tool_intent"
                    or intent.payload.get("invocation_id") != call_key or intent.payload.get("command_id") != self.record.command_id
                    or intent.payload.get("session_id") != self.session_id
                    or intent.idempotency != {"key": call_key, "stage": "tool_intent",
                                              "payload_sha256": session_payload_digest("tool_intent", intent.payload)}):
                raise TurnRecoveryRequired("tool intent is not on the active branch or its binding changed")
            identity = intent.payload
            receipt = tool_receipts.read(self.repository, **identity)
            if receipt is None:
                raise TurnEffectUnknown("tool has no durable original receipt; do not reexecute")
            receipts.append((call_key, identity, receipt))
        self.record = self.store.claim(turn_id, expected_version=self.record.version,
            owner=self.owner, lease_seconds=self.record.budget["timeout_s"] + 60)
        for call_key, identity, receipt in receipts:
            tool_receipts.repair_message(self.repository, **identity)
            self._edit(self.store.resolve_tool_call, tool_call_id=call_key, operation_key=call_key,
                       evidence={"receipt_entry_id": receipt.entry_id})
        if self.record.requires_reconcile:
            self._edit(self.store.mark_reconciled, evidence={"state_entry_id": state_entry_id})
        core._active_command_id = self.record.command_id
        for name in _STATE_FIELDS:
            setattr(core, name, state["state"][name])
        for name, value in retry_state.items():
            setattr(core, name, value)
        core._proposals_closed = closed
        core._user_text = state["user_text"]
        core._budget = type(core._budget).from_value(state["budget"])
        elapsed = max(self.record.wall_s_used, time.time() - self.started_at)
        self._active_since = time.monotonic() - elapsed
        core._turn_started_at = asyncio.get_running_loop().time() - elapsed
        core._turn_excluded_at_start = turn_clock.excluded_s()
        for kind, queue in (("steer", core._steer_queue), ("follow_up", core._follow_up_queue)):
            queue.clear()
            queue.extend(self.repository.get_entry(EntryRef(self.session_id, q["entry_id"])).payload["text"]
                         for q in self.record.queue if not q["consumed"] and q["kind"] == kind)
        exhausted = elapsed >= core._budget.timeout_s or (core._steps_used >= core._budget.max_steps
                                                         and state["stage"] not in {"assistant", "terminal", "phase_received", "phase_applied"})
        settle_only = state["stage"] in {"assistant", "phase_received", "phase_applied"} and core._steps_used >= core._budget.max_steps
        if settle_only and state["stage"] == "assistant":
            # Settle an already returned final answer / original receipts
            # without re-entering execution or granting another provider step.
            awaiting = False
            for call in state["assistant"].get("tool_calls", []):
                identity = self.identity(core, call)
                known = tool_receipts.read(self.repository, **identity)
                if known is None:
                    if not awaiting or identity["invocation_id"] in self.record.tool_calls:
                        exhausted = True
                else:
                    result = known.payload["tool_result"]
                    awaiting = awaiting or tool_receipts.review_ready(result["ok"], result["output"])
        # A terminal checkpoint needs no provider step, including a command
        # which spent its final allowed step producing that answer.
        if state["stage"] == "terminal":
            exhausted = False
        if not exhausted and not self.record.cancel_requested and state["stage"] != "terminal" and not settle_only:
            self._edit(self.store.transition, status="running")
        return state, exhausted, self.record.cancel_requested
