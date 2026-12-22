"""Restart the actual Core; unknown tool effects must never be resubmitted."""
import asyncio
import json
import multiprocessing
import os
from pathlib import Path

import pytest

from tests.operation_request_fixtures import async_test
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.model import ModelStreamEvent
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolResult
from workbench.agent.turn_journal import TurnEffectUnknown, TurnJournal, TurnRecoveryRequired, TurnRuntimeChanged
from workbench.agent.turn_store import TurnStore, TurnStoreError


class ProcessLost(BaseException):
    pass


CALL = {"tool_call_id": "call-a", "tool_id": "save", "arguments": {"value": "original"}}


class Adapter:
    def __init__(self, action="answer"):
        self.action, self.requests = action, []

    async def stream(self, request):
        self.requests.append(request)
        if self.action == "lost":
            raise ProcessLost()
        if self.action == "tool":
            self.action = "answer"
            yield ModelStreamEvent.tool_call_delta(request.request_id, CALL)
            yield ModelStreamEvent.done(request.request_id, "tool_calls")
        else:
            yield ModelStreamEvent.text_delta(request.request_id, "Saved.")
            yield ModelStreamEvent.done(request.request_id)


class Runtime:
    def __init__(self, root, *, lose_receipt=False):
        self.root, self.lose_receipt = root, lose_receipt

    async def execute(self, call, *, session_id, metadata):
        path = self.root / "effects.txt"
        with path.open("a") as out:
            out.write(metadata["invocation_id"] + "\n")
        if self.lose_receipt:
            raise ProcessLost()
        return ToolResult(tool_call_id=call["tool_call_id"], tool_id=call["tool_id"], ok=True,
                          output={"saved": "original", "counter_at_execution": 1})


def setup(tmp_path, adapter, *, runtime=None, create=True):
    repository = JsonlSessionRepository(tmp_path / "workbench")
    if create:
        repository.create_session("session-a", chain_id="chain-a", role="chain")
    store = TurnStore(tmp_path)
    journal = TurnJournal(store, repository, session_id="session-a", execution_mode="ask")
    core = AgentCore(repository, AgentEventStream(tmp_path / "workbench"), adapter,
                     session_id="session-a", tool_runtime=runtime, turn_journal=journal)
    return core, store, repository


async def _interrupt(core, question="Original question.", *, steps=4):
    with pytest.raises(ProcessLost):
        await core.prompt(question, budget={"max_steps": steps, "timeout_s": 30})


@pytest.mark.parametrize("stage", ["identity", "continuation", "observer", "status"])
@async_test
async def test_command_failures_leave_a_reusable_controller(tmp_path, monkeypatch, stage):
    core, store, repo = setup(tmp_path, Adapter())
    original_status = repo.update_status
    budget = {"max_steps": 2, "timeout_s": 30}

    def broken(*args, **kwargs):
        raise RuntimeError(stage)

    def status(session, value):
        if value != "running":
            broken()
        return original_status(session, value)

    with monkeypatch.context() as patch:
        if stage == "identity":
            patch.setattr("workbench.agent.core_parts.commands.identity_value", broken)
        if stage == "continuation":
            patch.setattr(core, "_last_person_text", broken)
        if stage == "observer":
            patch.setattr(core, "turn_end_observer", broken)
        if stage == "status":
            patch.setattr(repo, "update_status", status)
        with pytest.raises(RuntimeError, match=stage):
            await (core.continue_(budget=budget) if stage == "continuation" else core.prompt("First.", budget=budget))
    assert core.phase == "idle" and core._active_command_id is None
    assert core._active_request_id is None and not core._active_turn_started
    assert not store.list_active()
    assert await core.prompt("Next.", budget=budget) == "Saved."


@async_test
async def test_restart_decodes_only_the_active_command_and_latest_user_payload(tmp_path, monkeypatch):
    from workbench.agent import session

    core, store, repo = setup(tmp_path, Adapter("lost"))
    for i in range(12):
        repo.append("session-a", "message", {"role": "user", "content": f"past {i}"})
        repo.append("session-a", "turn_state", {"command_id": f"past{i}"})
    await _interrupt(core, "Current.", steps=3)
    [record] = store.list_active()
    fresh, _, _ = setup(tmp_path, Adapter(), create=False)
    read, decoded = session._entry_at, []
    def count(index, pos):
        entry = read(index, pos)
        decoded.append((entry.entry_type, entry.payload))
        return entry
    with monkeypatch.context() as patch:
        patch.setattr(session, "_entry_at", count)
        assert fresh._last_person_text() == "Current."
        assert len(decoded) == 1
        decoded.clear()
        assert await fresh.resume(record.turn_id) == "Saved."
        assert all(row["command_id"] == record.command_id for kind, row in decoded if kind == "turn_state")


@async_test
async def test_a_failed_durable_cancel_still_stops_the_local_tool_and_isolates_queues(tmp_path, monkeypatch):
    from workbench.agent.core import AgentRunBudget

    core, _, _ = setup(tmp_path, Adapter())
    core._begin(AgentRunBudget(max_steps=2, timeout_s=30))
    journal = core.turn_journal
    journal.start(core, "First.", continuation=False)
    await core.follow_up("For the first turn only.")
    await core.steer("Stop that operation.")
    signal = core._new_abort_event()
    task = core._active_tool_task = asyncio.create_task(asyncio.Event().wait())
    await asyncio.sleep(0)

    def broken():
        raise OSError("interrupted cancel write")

    with monkeypatch.context() as patch:
        patch.setattr(journal, "cancel", broken)
        with pytest.raises(OSError, match="interrupted cancel write"):
            await core.abort()
        assert signal.is_set() and task.cancelling() == 1
    await core.abort()
    assert task.cancelling() == 1
    with pytest.raises(asyncio.CancelledError):
        await task
    journal.interrupted(core)
    core._end()
    assert not core._steer_queue and not core._follow_up_queue
    assert not core._abort_requested and not core._timeout_requested


@pytest.mark.parametrize("value", [None, {}, {"_idle_steps": "0"}, {"_seen_evidence": [None]}])
def test_legacy_checkpoints_are_allowed_but_malformed_retry_state_is_refused(value):
    from workbench.agent.turn_journal import _checked_retry_state

    assert _checked_retry_state({}) == {}
    with pytest.raises(TurnRecoveryRequired, match="invalid retry state"):
        _checked_retry_state({"retry_state": value})


@async_test
async def test_restart_keeps_exhausted_retry_and_evidence_state(tmp_path):
    from workbench.agent.core import AgentRunBudget

    core, store, _ = setup(tmp_path, Adapter())
    journal = core.turn_journal
    with journal.ownership():
        core._begin(AgentRunBudget(max_steps=6, timeout_s=30))
        journal.start(core, "Continue the analysis.", continuation=False)
        core._argument_corrected = True
        core._idle_steps = 4
        core._replays_in_a_row = 2
        core._refused_tool_calls = {"attempt": 2}
        core._seen_evidence.add("run_id:first")
        journal.save(core, "ready")
        journal.interrupted(core)
        core._end()
    [record] = store.list_active()
    resumed, _, _ = setup(tmp_path, Adapter(), create=False)
    with resumed.turn_journal.ownership() as guard:
        resumed._begin(AgentRunBudget.from_value(record.budget), command_id=record.command_id)
        resumed.turn_journal.recover(resumed, record.turn_id, guard)
        assert (resumed._argument_corrected, resumed._idle_steps, resumed._replays_in_a_row,
                resumed._refused_tool_calls, resumed._seen_evidence) == (
            True, 4, 2, {"attempt": 2}, {"run_id:first"}
        ), "Restore the same retry budget and evidence before admitting another action"
        resumed.turn_journal.interrupted(resumed)
        resumed._end()


@pytest.mark.parametrize("interrupt", [False, True])
@async_test
async def test_wait_for_first_review_and_preserve_every_batch_receipt_on_last_step(tmp_path, monkeypatch, interrupt):
    executed = []
    class Batch(Adapter):
        async def stream(self, request):
            self.requests.append(request)
            for name in ("one", "two", "three"):
                yield ModelStreamEvent.tool_call_delta(request.request_id, {**CALL, "tool_call_id": name})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")
    class Propose:
        async def execute(self, call, **_):
            name = call["tool_call_id"]
            executed.append(name)
            return ToolResult(name, call["tool_id"], True, {"requires_confirmation": True,
                              "proposal": {"operation_id": "analysis." + name, "proposal_id": name}})
    adapter = Batch()
    core, store, repo = setup(tmp_path, adapter, runtime=Propose())
    prompt = core.prompt("Prepare the analysis.", budget={"max_steps": 1, "timeout_s": 30})
    if interrupt:
        original = core.turn_journal.result_message
        def lose(*args):
            original(*args)
            raise ProcessLost()
        monkeypatch.setattr(core.turn_journal, "result_message", lose)
        with pytest.raises(ProcessLost):
            await prompt
        [record] = store.list_active()
        core, store, repo = setup(tmp_path, adapter, runtime=Propose(), create=False)
        answer = await core.resume(record.turn_id)
    else:
        answer = await prompt
    assert executed == ["one"] and len(adapter.requests) == 1
    branch = repo.get_branch("session-a")
    messages = [e.payload for e in branch if e.entry_type == "message"]
    assert messages[-1]["stop_reason"] == "proposal_ready" and messages[-1]["content"] == answer
    assert "analysis.one" in answer
    assert [e.payload["tool_call_id"] for e in branch if e.entry_type == "tool_intent"] == ["one"]
    receipts = [e.payload for e in branch if e.entry_type == "tool_receipt"]
    assert [r["tool_call_id"] for r in receipts] == ["one", "two", "three"]
    assert [json.loads(m["content"]) for m in messages if m["role"] == "tool"] == [r["tool_result"] for r in receipts]
    for item in receipts[1:]:
        result = item["tool_result"]
        assert not result["ok"] and result["error"] == "awaiting_confirmation"
        assert result["output"]["executed"] is False and "bounded_recovery" not in result
    assert not store.list_active()


@async_test
async def test_restart_repairs_original_receipt_without_reexecuting_tool(tmp_path, monkeypatch):
    runtime = Runtime(tmp_path)
    core, store, repo = setup(tmp_path, Adapter("tool"), runtime=runtime)
    original = repo.append_once

    def lose_before_message(*args, **kwargs):
        if kwargs.get("stage") == "tool_result":
            raise ProcessLost()
        return original(*args, **kwargs)

    monkeypatch.setattr(repo, "append_once", lose_before_message)
    await _interrupt(core, "Save original.", steps=3)
    [interrupted] = store.list_active()
    assert interrupted.steps_used == 1 and interrupted.status == "interrupted"
    assert (tmp_path / "effects.txt").read_text().count("\n") == 1
    adapter = Adapter()
    resumed, fresh, repository = setup(tmp_path, adapter, runtime=runtime, create=False)
    assert await resumed.resume(interrupted.turn_id) == "Saved."
    final = fresh.get(interrupted.turn_id)
    assert final.status == "completed" and final.steps_used == 2
    assert (tmp_path / "effects.txt").read_text().count("\n") == 1
    messages = adapter.requests[0].messages
    assert [m["role"] for m in messages] == ["user", "assistant", "tool"]
    assert '"counter_at_execution": 1' in messages[-1]["content"]
    assert len([e for e in repository.get_branch("session-a")
                if e.payload.get("role") == "tool"]) == 1
    assert {e.payload["command_id"] for e in repository.get_branch("session-a")
            if e.entry_type == "message"} == {interrupted.command_id}


@async_test
async def test_effect_without_receipt_stays_interrupted_and_is_never_reexecuted(tmp_path):
    runtime = Runtime(tmp_path, lose_receipt=True)
    core, store, _ = setup(tmp_path, Adapter("tool"), runtime=runtime)
    await _interrupt(core, "Save original.", steps=3)
    [record] = store.list_active()
    adapter = Adapter()
    resumed, fresh, _ = setup(tmp_path, adapter, runtime=runtime, create=False)
    with pytest.raises(TurnEffectUnknown, match="receipt"):
        await resumed.resume(record.turn_id)
    assert not adapter.requests
    assert fresh.get(record.turn_id).status == "interrupted"
    assert (tmp_path / "effects.txt").read_text().count("\n") == 1


@pytest.mark.parametrize("max_steps,expected", [(3, "completed"), (1, "failed")])
@async_test
async def test_provider_interruption_preserves_charged_step_and_original_input(tmp_path, max_steps, expected):
    core, store, _ = setup(tmp_path, Adapter("lost"))
    await _interrupt(core, steps=max_steps)
    [record] = store.list_active()
    assert record.steps_used == 1
    adapter = Adapter()
    resumed, fresh, repo = setup(tmp_path, adapter, create=False)
    await resumed.resume(record.turn_id)
    final = fresh.get(record.turn_id)
    assert final.status == expected
    assert final.steps_used == (2 if max_steps == 3 else 1)
    assert len(adapter.requests) == (1 if max_steps == 3 else 0)
    assert len([e for e in repo.get_branch("session-a") if e.payload.get("role") == "user"]) == 1


@async_test
async def test_durable_steering_is_applied_before_the_next_provider_request(tmp_path):
    class QueueThenLose(Adapter):
        async def stream(self, request):
            await core.steer("Use the corrected outcome.")
            raise ProcessLost()
            yield
    core, store, _ = setup(tmp_path, QueueThenLose())
    await _interrupt(core)
    [record] = store.list_active()
    assert len(record.queue) == 1 and not record.queue[0]["consumed"]
    adapter = Adapter()
    resumed, fresh, repo = setup(tmp_path, adapter, create=False)
    await resumed.resume(record.turn_id)
    assert adapter.requests[0].messages[-1] == {"role": "user", "content": "Use the corrected outcome."}
    assert fresh.get(record.turn_id).queue[0]["consumed"]
    assert [e.payload["user_text"] for e in repo.get_branch("session-a")
            if e.entry_type == "turn_state"][-1] == "Use the corrected outcome."
    assert len([e for e in repo.get_branch("session-a")
                if e.payload.get("content") == "Use the corrected outcome."]) == 1


@async_test
async def test_cancel_intent_survives_restart_without_another_provider_request(tmp_path):
    core, store, _ = setup(tmp_path, Adapter("lost"))
    await _interrupt(core)
    [record] = store.list_active()
    store.request_cancel(record.turn_id, expected_version=record.version)
    adapter = Adapter()
    resumed, fresh, _ = setup(tmp_path, adapter, create=False)
    await resumed.resume(record.turn_id)
    assert fresh.get(record.turn_id).status == "cancelled"
    assert not adapter.requests


@async_test
async def test_cancelled_provider_eof_is_not_completed_and_keeps_unconsumed_steering(tmp_path):
    """The browser pause adapter closes at abort instead of emitting another event."""
    started = asyncio.Event()

    class UntilCancelled:
        async def stream(self, request):
            yield ModelStreamEvent.text_delta(request.request_id, "The approved plan is ready.")
            started.set()
            await request.abort_event.wait()
            return

    core, store, repo = setup(tmp_path, UntilCancelled())
    running = asyncio.create_task(core.prompt("Run the approved analysis.",
                                            budget={"max_steps": 4, "timeout_s": 30}))
    await started.wait()
    await core.steer("Keep the original outcome.")
    turn_id = core.turn_journal.record.turn_id
    await core.abort()
    await running

    turn = store.get(turn_id)
    assert turn.status == "cancelled" and turn.cancel_requested is True
    assert turn.steps_used == 1
    assert len(turn.queue) == 1 and turn.queue[0]["consumed"] is False
    final = [entry for entry in repo.get_branch("session-a")
             if entry.entry_type == "message" and entry.payload.get("role") == "assistant"][-1]
    assert final.payload["stop_reason"] == "aborted"
    assert any(event.event_type == "aborted" for event in core.events.replay("session-a"))


def _exit_after_receipt(root):
    root = Path(root)
    async def scenario():
        core, _, repo = setup(root, Adapter("tool"), runtime=Runtime(root))
        original = repo.append_once
        def exit_at_message(*args, **kwargs):
            if kwargs.get("stage") == "tool_result":
                os._exit(73)
            return original(*args, **kwargs)
        repo.append_once = exit_at_message
        await core.prompt("Save original.", budget={"max_steps": 4, "timeout_s": 30})
    asyncio.run(scenario())


def test_os_process_death_releases_guard_and_repairs_the_original_receipt(tmp_path):
    process = multiprocessing.get_context("spawn").Process(target=_exit_after_receipt, args=(str(tmp_path),))
    process.start()
    process.join(15)
    try:
        assert process.exitcode == 73
        [record] = TurnStore(tmp_path).list_active()
        assert record.status == "running"  # No Python finally ran in the child.
        async def recover():
            adapter = Adapter()
            core, fresh, _ = setup(tmp_path, adapter, runtime=Runtime(tmp_path), create=False)
            await core.resume(record.turn_id)
            assert fresh.get(record.turn_id).status == "completed"
            assert len(adapter.requests) == 1
        asyncio.run(recover())
        assert (tmp_path / "effects.txt").read_text().count("\n") == 1
    finally:
        if process.is_alive():
            process.terminate()
            process.join(5)


@async_test
async def test_recovery_refuses_changed_runtime_contract_before_a_provider_call(tmp_path):
    core, store, _ = setup(tmp_path, Adapter("lost"))
    core.model_config_identity = {"model": "frozen", "temperature": 0}
    await _interrupt(core)
    [record] = store.list_active()
    adapter = Adapter()
    resumed, _, _ = setup(tmp_path, adapter, create=False)
    resumed.model_config_identity = {"model": "changed", "temperature": 0}
    with pytest.raises(TurnRuntimeChanged, match="runtime contract"):
        await resumed.resume(record.turn_id)
    assert not adapter.requests


@async_test
async def test_an_unfinished_turn_can_be_ended_without_a_provider_call_and_the_conversation_continues(tmp_path):
    core, store, _ = setup(tmp_path, Adapter("lost"))
    core.model_config_identity = {"model": "frozen", "temperature": 0}
    await _interrupt(core)
    [record] = store.list_active()
    adapter = Adapter()
    resumed, fresh, repo = setup(tmp_path, adapter, create=False)
    resumed.model_config_identity = {"model": "changed", "temperature": 0}
    with pytest.raises(TurnRuntimeChanged):
        await resumed.resume(record.turn_id)
    assert repo.get_metadata("session-a")["status"] == "interrupted"
    reply = await resumed.end_turn(record.turn_id)
    assert reply["stop_reason"] == "error" and reply["error"] == "turn_ended"
    assert reply["command_id"] == record.command_id and not adapter.requests
    final = fresh.get(record.turn_id)
    assert final.status == "failed" and final.steps_used == record.steps_used
    assert final.reconciliation["ended_reply_entry_id"]
    assert fresh.list_active() == [] and repo.get_metadata("session-a")["status"] == "failed"
    await resumed.prompt("Next question.", budget={"max_steps": 2, "timeout_s": 30})
    assert len(adapter.requests) == 1


@async_test
async def test_a_turn_with_an_unknown_tool_effect_cannot_be_ended(tmp_path):
    runtime = Runtime(tmp_path, lose_receipt=True)
    core, store, _ = setup(tmp_path, Adapter("tool"), runtime=runtime)
    await _interrupt(core, "Save original.", steps=3)
    [record] = store.list_active()
    resumed, fresh, repo = setup(tmp_path, Adapter(), runtime=runtime, create=False)
    with pytest.raises(TurnEffectUnknown, match="receipt"):
        await resumed.end_turn(record.turn_id)
    after = fresh.get(record.turn_id)
    assert after.status == "interrupted" and after.lease_owner is None
    assert repo.get_metadata("session-a")["status"] == "interrupted"
    assert not [e for e in repo.get_branch("session-a") if e.payload.get("error") == "turn_ended"]
    assert (tmp_path / "effects.txt").read_text().count("\n") == 1


@async_test
async def test_checkpoints_hold_a_digest_of_the_runtime_contract(tmp_path):
    core, _, repository = setup(tmp_path, Adapter("lost"))
    await _interrupt(core)
    states = [e.payload for e in repository.get_branch("session-a") if e.entry_type in {"turn_state", "turn_input"}]
    assert states and not any('"runtime_contract"' in json.dumps(p) for p in states)


def test_catalog_checkpoint_digest_matches_past_contract_and_observes_nested_changes(tmp_path, monkeypatch):
    import hashlib
    from workbench.agent.tools import ToolDefinition, ToolRegistry
    from workbench.agent.turn_journal import _runtime_contract_sha256

    core, _, _ = setup(tmp_path, Adapter())
    registry = ToolRegistry()
    schema = {"type": "object", "properties": {"field": {"type": "number"}}}
    registry.register(ToolDefinition("read", "v1", schema, "none", lambda args, ctx: {}))
    core.attach_tools(registry.catalog(), registry)
    expected = {"model": core.model_name, "model_config": core.model_config_identity, "tools": registry.descriptors(),
                "compaction": core.compaction_policy.to_dict() if core.compaction_policy else None}
    if core.progressive:
        from workbench.agent.progressive import PROFILE
        expected["discovery"] = PROFILE
    digest = hashlib.sha256(json.dumps(expected, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())
    monkeypatch.setattr(ToolDefinition, "descriptor", lambda self: pytest.fail("Do not republish tools to save state"))
    assert _runtime_contract_sha256(core) == digest.hexdigest()
    schema["properties"]["field"]["type"] = "string"
    assert _runtime_contract_sha256(core) != digest.hexdigest(), "Recheck mutable contracts on resume"
    core.tools = [{"type": "function", "function": {"name": name}} for name in ("a", "b")]
    first = _runtime_contract_sha256(core)
    core.tools[0]["function"]["name"] = "different"
    assert first != _runtime_contract_sha256(core), "Keep every provider-native declaration in the recovery digest"


def test_recovery_accepts_a_checkpoint_written_with_the_full_contract(tmp_path):
    from workbench.agent.turn_journal import _runtime_contract, _runtime_contract_unchanged

    class Core:
        model_name, model_config_identity, tools, compaction_policy = "m", {"t": 0}, [{"tool_id": "x"}], None

    written_before = {"runtime_contract": _runtime_contract(Core)}
    assert _runtime_contract_unchanged(written_before, Core)
    Core.model_name = "changed"
    assert not _runtime_contract_unchanged(written_before, Core)


@async_test
async def test_downtime_does_not_refund_the_wall_budget(tmp_path, monkeypatch):
    from workbench.agent import turn_journal
    core, store, _ = setup(tmp_path, Adapter("lost"))
    await _interrupt(core)
    [record] = store.list_active()
    original_clock = turn_journal.time.time
    monkeypatch.setattr(turn_journal.time, "time", lambda: original_clock() + 40)
    adapter = Adapter()
    resumed, fresh, _ = setup(tmp_path, adapter, create=False)
    await resumed.resume(record.turn_id)
    final = fresh.get(record.turn_id)
    assert not adapter.requests
    assert final.status == "failed" and final.wall_s_used >= 40
    assert final.steps_used == 1


@async_test
async def test_missing_receipt_does_not_leave_a_live_recovery_claim(tmp_path):
    core, store, _ = setup(tmp_path, Adapter("tool"), runtime=Runtime(tmp_path, lose_receipt=True))
    await _interrupt(core, "Save original.")
    [record] = store.list_active()
    for _ in range(2):
        resumed, fresh, _ = setup(tmp_path, Adapter(), runtime=Runtime(tmp_path), create=False)
        with pytest.raises(TurnRecoveryRequired, match="receipt"):
            await resumed.resume(record.turn_id)
        assert fresh.get(record.turn_id).lease_owner is None


@async_test
async def test_accepted_turn_resumes_from_frozen_input_before_its_first_claim(tmp_path, monkeypatch):
    adapter = Adapter()
    core, store, _ = setup(tmp_path, adapter)
    monkeypatch.setattr(store, "claim", lambda *args, **kwargs: (_ for _ in ()).throw(ProcessLost()))
    await _interrupt(core, "Accepted original.")
    [record] = store.list_active()
    assert record.status == "accepted" and not adapter.requests
    resumed, fresh, repo = setup(tmp_path, Adapter(), create=False)
    assert await resumed.resume(record.turn_id) == "Saved."
    assert fresh.get(record.turn_id).steps_used == 1
    assert len([e for e in repo.get_branch("session-a") if e.payload.get("role") == "user"]) == 1


@pytest.mark.parametrize("kind", ["follow_up", "steer"])
@async_test
async def test_consumed_queue_input_is_not_lost_before_the_provider_checkpoint(tmp_path, monkeypatch, kind):
    class QueueAndAnswer(Adapter):
        async def stream(self, request):
            await getattr(core, kind)("Accepted next question.")
            yield ModelStreamEvent.text_delta(request.request_id, "First answer.")
            yield ModelStreamEvent.done(request.request_id)
    core, store, _ = setup(tmp_path, QueueAndAnswer())
    original = store.consume_queue
    def consume_then_lose(*args, **kwargs):
        original(*args, **kwargs)
        raise ProcessLost()
    monkeypatch.setattr(store, "consume_queue", consume_then_lose)
    await _interrupt(core)
    [record] = store.list_active()
    assert record.queue[0]["consumed"]
    adapter = Adapter()
    resumed, fresh, repo = setup(tmp_path, adapter, create=False)
    await resumed.resume(record.turn_id)
    assert len(adapter.requests) == 1
    assert adapter.requests[0].messages[-1]["content"] == "Accepted next question."
    assert [e.payload["user_text"] for e in repo.get_branch("session-a")
            if e.entry_type == "turn_state"][-1] == "Accepted next question."
    assert len([e for e in repo.get_branch("session-a")
                if e.payload.get("content") == "Accepted next question."]) == 1
    assert fresh.get(record.turn_id).steps_used == 2


@async_test
async def test_input_append_intent_without_a_log_entry_uses_the_prepared_checkpoint(tmp_path, monkeypatch):
    core, store, repo = setup(tmp_path, Adapter())
    original = repo._finish_append_intent
    def lose_before_user_log(session_id, intent, **kwargs):
        if intent["idempotency"]["stage"] == "initial_user":
            raise ProcessLost()
        return original(session_id, intent, **kwargs)
    monkeypatch.setattr(repo, "_finish_append_intent", lose_before_user_log)
    await _interrupt(core, "Frozen original.")
    [record] = store.list_active()
    adapter = Adapter()
    resumed, fresh, repository = setup(tmp_path, adapter, create=False)
    await resumed.resume(record.turn_id)
    assert fresh.get(record.turn_id).steps_used == 1
    assert adapter.requests[0].messages == [{"role": "user", "content": "Frozen original."}]
    assert len([e for e in repository.get_branch("session-a") if e.payload.get("role") == "user"]) == 1


@async_test
async def test_completed_terminal_checkpoint_does_not_spend_another_step(tmp_path, monkeypatch):
    core, store, _ = setup(tmp_path, Adapter())
    original = store.transition
    def lose_before_terminal(turn_id, status, **kwargs):
        if status == "completed":
            raise ProcessLost()
        return original(turn_id, status, **kwargs)
    monkeypatch.setattr(store, "transition", lose_before_terminal)
    await _interrupt(core, "Finish.", steps=1)
    [record] = store.list_active()
    adapter = Adapter()
    resumed, fresh, _ = setup(tmp_path, adapter, create=False)
    assert await resumed.resume(record.turn_id) == "Saved."
    assert not adapter.requests
    assert fresh.get(record.turn_id).status == "completed"
    assert fresh.get(record.turn_id).steps_used == 1


@async_test
async def test_final_charged_step_repairs_receipt_but_never_grants_a_provider_retry(tmp_path, monkeypatch):
    core, store, repo = setup(tmp_path, Adapter("tool"), runtime=Runtime(tmp_path))
    original = repo.append_once
    def lose_before_message(*args, **kwargs):
        if kwargs.get("stage") == "tool_result":
            raise ProcessLost()
        return original(*args, **kwargs)
    monkeypatch.setattr(repo, "append_once", lose_before_message)
    await _interrupt(core, "Save original.", steps=1)
    [record] = store.list_active()
    adapter = Adapter()
    resumed, fresh, repository = setup(tmp_path, adapter, runtime=Runtime(tmp_path), create=False)
    await resumed.resume(record.turn_id)
    assert not adapter.requests
    assert fresh.get(record.turn_id).steps_used == 1
    assert fresh.get(record.turn_id).status == "failed"
    assert len([e for e in repository.get_branch("session-a") if e.payload.get("role") == "tool"]) == 1
    assert (tmp_path / "effects.txt").read_text().count("\n") == 1


def test_a_machine_sleep_during_a_model_call_does_not_lose_the_turn(tmp_path, monkeypatch):
    """IV Auto, 2026-10-31: the Mac slept 22 min during one request. The turn's own
    clock is monotonic and stopped; the wall-clock lease and wall_s_used did not, so
    the owner, alone and unfenced, was refused at its next checkpoint (HTTP 409)."""

    wall = [1000.0]
    monkeypatch.setattr("workbench.agent.turn_journal.time.time", lambda: wall[0])

    class SleepingAdapter(Adapter):
        async def stream(self, request):
            wall[0] += 5000  # the wall clock jumps; the monotonic clock does not
            async for event in super().stream(request):
                yield event

    async def scenario():
        repository = JsonlSessionRepository(tmp_path / "workbench")
        repository.create_session("session-a", chain_id="chain-a", role="chain")
        store = TurnStore(tmp_path, clock=lambda: wall[0])
        journal = TurnJournal(store, repository, session_id="session-a", execution_mode="ask")
        core = AgentCore(repository, AgentEventStream(tmp_path / "workbench"), SleepingAdapter(),
                         session_id="session-a", turn_journal=journal)
        assert await core.prompt("Answer.", budget={"max_steps": 3, "timeout_s": 30}) == "Saved."
        record = store.get(journal.record.turn_id)
        assert record.status == "completed"
        assert record.wall_s_used < 30  # the sleep is not spent budget
    asyncio.run(scenario())


def test_a_fenced_owner_is_still_refused_after_its_lease_lapsed(tmp_path):
    wall = [100.0]
    store = TurnStore(tmp_path, clock=lambda: wall[0])
    record = store.create("session", "entry", budget={"max_steps": 3, "timeout_s": 30})
    record = store.claim(record.turn_id, expected_version=record.version, owner="old", lease_seconds=10)
    fence = record.lease_epoch
    wall[0] = 200.0
    # Lapsed, nobody took it: the same owner and epoch may extend it.
    record = store.renew(record.turn_id, expected_version=record.version, owner="old", fence=fence, lease_seconds=10)
    assert record.lease_expires_at == 210.0
    wall[0] = 300.0
    taken = store.claim(record.turn_id, expected_version=record.version, owner="new", lease_seconds=10)
    assert taken.lease_epoch != fence
    with pytest.raises(TurnStoreError):
        store.renew(taken.turn_id, expected_version=taken.version, owner="old", fence=fence, lease_seconds=10)


def test_a_turn_saved_by_v191_during_a_numeric_repair_resumes_by_withdrawing_the_draft(tmp_path, monkeypatch):
    """v1.9.1 saved stage "repair" before it withdrew a draft whose numbers matched no result.
    A turn interrupted between the two resumes on this version: the draft is recorded as withdrawn,
    the correction goes to the model, and the model answers again without another user message."""
    repair = {"content": "The coefficient is 9.99.", "unverified": [{"value": "9.99"}],
              "correction": "9.99 matches no result; cite the estimate from the run.",
              "context_fingerprint": "fingerprint-v191"}

    async def scenario():
        core, store, repo = setup(tmp_path, Adapter())
        original = repo.append_once

        def lose_after_the_repair_checkpoint(session_id, entry_type, payload, **kwargs):
            if entry_type == "message" and payload.get("role") == "assistant":
                core.turn_journal.save(core, "repair", repair=repair)
                raise ProcessLost()
            return original(session_id, entry_type, payload, **kwargs)

        monkeypatch.setattr(repo, "append_once", lose_after_the_repair_checkpoint)
        with pytest.raises(ProcessLost):
            await core.prompt("What is the coefficient?", budget={"max_steps": 3, "timeout_s": 30})
        [interrupted] = store.list_active()
        adapter = Adapter()
        resumed, fresh, repository = setup(tmp_path, adapter, create=False)

        assert await resumed.resume(interrupted.turn_id) == "Saved."
        assert fresh.get(interrupted.turn_id).status == "completed"
        branch = repository.get_branch("session-a")
        [withdrawn] = [e for e in branch if e.entry_type == "message" and e.payload.get("stop_reason") == "revised"]
        assert withdrawn.payload["content"] == repair["content"]
        assert withdrawn.payload["numeric_check"] == {"unverified": repair["unverified"]}
        [correction] = [e for e in branch if e.entry_type == "custom_message"
                        and e.payload.get("message_type") == "numeric_check"]
        assert correction.payload["content"] == repair["correction"] and correction.payload["audience"] == "model"
        assert len(adapter.requests) == 1
        assert repair["correction"] in json.dumps(adapter.requests[0].messages, ensure_ascii=False)
        assert [e.payload["content"] for e in branch if e.entry_type == "message"
                and e.payload.get("role") == "user"] == ["What is the coefficient?"]
    asyncio.run(scenario())
