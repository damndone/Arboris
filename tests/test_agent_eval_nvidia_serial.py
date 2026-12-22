"""Offline cross-process serial HTTP while tasks may overlap local work."""
import asyncio
import importlib
import importlib.util
import json
import multiprocessing
from pathlib import Path
import time

import httpx
import pytest

from agent_eval import budget
from agent_eval.recorder import _RecordingTransport, _Tape, provider_tape
from tests.test_agent_eval_nvidia_guard import BASE, BODY, MODEL, USAGE, available_test_storage, guard


def serial_type():
    spec = importlib.util.find_spec('agent_eval.nvidia_serial')
    assert spec is not None, 'missing explicit serial coordinator; do not relax the original guard'
    return importlib.import_module('agent_eval.nvidia_serial').NvidiaSerialCoordinator


def _child_request(directory, barrier, report):
    """Real independent process and real file locks; fake accounting, no HTTP."""
    from agent_eval.budget import NvidiaFreeEndpointGuard
    root = Path(directory)
    g = NvidiaFreeEndpointGuard(root / 'dev.json', provider_id='nvidia-nemotron-free',
        base_url=BASE, model=MODEL, round_kind='dev8', allow_low_space_this_round=True,
        shared_serial_ledger=root / 'serial.json')
    barrier.wait(timeout=10)

    async def request():
        await g.wait_for_request_slot()
        key = g.reserve(json.dumps(BODY).encode())
        started = time.time()
        await asyncio.sleep(0.05)
        g.settle(key, USAGE)
        report.put((started, time.time()))

    asyncio.run(request())


def test_two_processes_preserve_single_reservation_and_global_start_gap(tmp_path):
    serial_type()
    ctx = multiprocessing.get_context('spawn')
    barrier, report = ctx.Barrier(2), ctx.Queue()
    workers = [ctx.Process(target=_child_request, args=(str(tmp_path), barrier, report)) for _ in range(2)]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=20)
        assert [worker.exitcode for worker in workers] == [0, 0]
        spans = sorted([report.get(timeout=2), report.get(timeout=2)])
        assert spans[1][0] - spans[0][0] >= 1.99
        assert spans[1][0] >= spans[0][1], 'HTTP slots overlapped'
        state = json.loads((tmp_path / 'dev.json').read_text())
        assert state['requests'] == state['calls'] == 2 and not state['reservations']
        serial = json.loads((tmp_path / 'serial.json').read_text())
        assert len(serial['starts']) == 2 and serial['active'] is None and not serial['stopped']
        assert serial['starts'][1]['at'] - serial['starts'][0]['at'] >= 2
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=2)


def test_waiter_observes_shared_stop_without_reservation_or_retry(tmp_path):
    cls = serial_type()
    holder, waiter = cls(tmp_path / 'serial.json'), cls(tmp_path / 'serial.json')

    async def scenario():
        await holder.acquire()
        waiting = asyncio.create_task(waiter.acquire())
        await asyncio.sleep(0.03)
        holder.stop('offline shared stop')
        with pytest.raises(budget.BudgetStop, match='offline shared stop'):
            await asyncio.wait_for(waiting, timeout=1)
        assert not waiter.held and waiter.wait_s > 0
        holder.release()

    asyncio.run(scenario())
    assert not json.loads((tmp_path / 'serial.json').read_text())['starts']


@pytest.mark.parametrize("cause", ["stop", "unknown"])
def test_other_lane_stops_even_after_acquiring_a_lease_and_entering_pacing(tmp_path, monkeypatch, cause):
    from agent_eval import nvidia_serial

    monkeypatch.setenv("WORKBENCH_EVAL_SHARED_PACE", str(tmp_path / "pace"))
    cls = serial_type()
    active, queued = cls(tmp_path / "a.json"), cls(tmp_path / "b.json")
    asyncio.run(active.acquire())
    asyncio.run(queued.acquire())
    active.record_start(reservation="first", round_ledger="a", request_sha256="first")
    nvidia_serial.shared_pace().hold_after_429()
    clock = [time.time()]
    monkeypatch.setattr(nvidia_serial.time, "time", lambda: clock[0])

    def during_wait(seconds):
        if active.held:
            if cause == "stop":
                active.stop("Connection failed")
            active.release(preserve_unknown=cause == "unknown")
        clock[0] += seconds

    monkeypatch.setattr(nvidia_serial.time, "sleep", during_wait)
    try:
        with pytest.raises(budget.BudgetStop, match="shared"):
            queued.record_start(reservation="second", round_ledger="b", request_sha256="second")
    finally:
        queued.release()
    assert not queued.state["starts"], "A shared halt must prevent registration by an already queued lane"
    assert len(active.state["starts"]) == 1
    if cause == "unknown":
        assert active.state["active"]["outcome"] == "unknown; retained"
    with pytest.raises(budget.BudgetStop):
        asyncio.run(cls(tmp_path / "c.json").acquire())
    monkeypatch.setenv("WORKBENCH_EVAL_SHARED_PACE", str(tmp_path / "independent"))
    independent = cls(tmp_path / "other.json")
    asyncio.run(independent.acquire())
    independent.release()


def test_shared_pace_uses_actual_registration_after_a_longer_lane_wait(tmp_path, monkeypatch):
    from agent_eval import nvidia_serial

    clock = [1000.0]
    monkeypatch.setattr(nvidia_serial.time, "time", lambda: clock[0])
    monkeypatch.setattr(nvidia_serial.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setenv("WORKBENCH_EVAL_SHARED_PACE", str(tmp_path / "pace"))
    starts = []
    for name in ("a", "a", "b"):
        lane = serial_type()(tmp_path / f"{name}.json")
        asyncio.run(lane.acquire())
        try:
            lane.record_start(reservation=str(len(starts)), round_ledger=name, request_sha256="same")
            starts.append(lane.state["starts"][-1]["at"])
        finally:
            lane.release()
    assert [round(s - starts[0], 6) for s in starts] == [0, 2, 3.6], "Pace actual starts, not queued reservations"


def test_orphaned_serial_owner_cannot_be_claimed_as_success(tmp_path):
    cls = serial_type()
    old = cls(tmp_path / 'serial.json')
    asyncio.run(old.acquire())
    old.release(preserve_unknown=True)
    new = cls(tmp_path / 'serial.json')
    with pytest.raises(budget.BudgetStop):
        asyncio.run(new.acquire())
    assert new.stopped and new.state['active'] is not None


def test_recorded_success_settles_after_shared_stop_without_zeroing_usage(tmp_path, monkeypatch):
    g, _ = guard(tmp_path, monkeypatch, shared_serial_ledger=tmp_path / 'serial.json')
    coordinator = g.serial_coordinator

    def handle(request):
        coordinator.stop('offline stop while one response is returning')
        return httpx.Response(200, json={'choices': [], 'usage': USAGE})

    async def scenario():
        transport = _RecordingTransport(_Tape(tmp_path / 'tape.jsonl', 'record'),
            httpx.MockTransport(handle), budget=g)
        async with httpx.AsyncClient(transport=transport) as client:
            response = await client.post(BASE + '/chat/completions', json=BODY)
            assert response.status_code == 200
            with pytest.raises(budget.BudgetStop):
                await client.post(BASE + '/chat/completions', json=BODY)

    asyncio.run(scenario())
    assert g.state['requests'] == g.state['calls'] == 1
    assert g.state['charges'][0]['usage'] == USAGE and not g.state['reservations']
    row, = [json.loads(line) for line in (tmp_path / 'tape.jsonl').read_text().splitlines()]
    assert row['status'] == 200 and row['usage'] == USAGE
    assert coordinator.stopped and coordinator.state['active'] is None


def test_adapter_waits_before_original_idle_timer_and_restores_method(tmp_path, monkeypatch):
    from workbench.agent import model
    from workbench.agent.model import ModelRequest, ModelStreamEvent, OpenAICompatibleModelAdapter
    from workbench.llm.config import LLMConfig
    cls = serial_type()
    holder = cls(tmp_path / 'serial.json')
    g, _ = guard(tmp_path, monkeypatch, shared_serial_ledger=tmp_path / 'serial.json')
    entered = []

    async def original(adapter, request):
        entered.append(time.monotonic())
        yield ModelStreamEvent.from_error(request.request_id, 'offline no provider')

    monkeypatch.setattr(model.OpenAICompatibleModelAdapter, 'stream', original)

    async def scenario():
        await holder.acquire()
        with provider_tape(tmp_path / 'tape.jsonl', budget=g):
            adapter = OpenAICompatibleModelAdapter(LLMConfig(base_url=BASE, api_key='offline', model=MODEL,
                provider_id='nvidia-nemotron-free'), idle_timeout_s=0.01)
            request = ModelRequest(messages=[{'role': 'user', 'content': 'offline'}])
            stream = adapter.stream(request)
            pending = asyncio.create_task(anext(stream))
            await asyncio.sleep(0.04)
            assert not entered, 'original model idle timer began while globally queued'
            holder.release()
            event = await asyncio.wait_for(pending, timeout=1)
            assert event.type == 'error'
            await stream.aclose()
        assert model.OpenAICompatibleModelAdapter.stream is original

    asyncio.run(scenario())
    assert entered and g.serial_queue_wait_s >= 0.03
    assert g.state['requests'] == 0 and g.state['calls'] == 0


def test_serial_binding_cannot_change_on_restart(tmp_path, monkeypatch):
    g, _ = guard(tmp_path, monkeypatch, shared_serial_ledger=tmp_path / 'serial.json')
    before = g.path.read_bytes()
    with pytest.raises(ValueError, match='serial'):
        guard(tmp_path, monkeypatch)
    assert g.path.read_bytes() == before


def test_serial_lease_is_retained_through_the_original_retry_ticket(tmp_path, monkeypatch):
    from tests.test_agent_eval_nvidia_recovery import OVERLOAD
    cls = serial_type()
    g, now = guard(tmp_path, monkeypatch, shared_serial_ledger=tmp_path / 'serial.json',
        overload_recovery_ledger=tmp_path / 'recovery.json')
    waiter = cls(tmp_path / 'serial.json')
    payload = json.dumps(BODY).encode()

    async def scenario():
        await g.wait_for_request_slot()
        key = g.reserve(payload)
        with pytest.raises(budget.NvidiaOverloadRetry) as failure:
            g.recover_overload(200, OVERLOAD, key)
        queued = asyncio.create_task(waiter.acquire())
        await asyncio.sleep(0.03)
        assert not queued.done() and g.serial_coordinator.held
        assert g.overload_recovery.state['pending'] == failure.value.ticket
        now[0] += failure.value.delay_s
        g.overload_recovery.ready(failure.value.ticket)
        g._retry_ticket = failure.value.ticket
        retry_key = g.reserve(payload)
        assert not queued.done() and g.overload_recovery.state['pending'] is None
        g.settle(retry_key, USAGE)
        await asyncio.wait_for(queued, timeout=1)
        waiter.release()

    asyncio.run(scenario())
    assert g.state['requests'] == 2 and g.state['calls'] == 1 and not g.state['reservations']
    assert g.overload_recovery.state['retries'] == 1
    assert len(g.state['accepted_unknown_requests']) == 1
    assert len(g.serial_coordinator.state['starts']) == 2
    first, second = g.serial_coordinator.state["starts"]
    assert first["queue_s"] == g.serial_queue_wait_s and second["queue_s"] == 0
    assert first["pace_s"] >= 0 and second["pace_s"] >= 0


def test_shared_pace_spaces_starts_across_lanes_and_a_429_holds_them_back(tmp_path, monkeypatch):
    from agent_eval import nvidia_serial
    from agent_eval.nvidia_serial import SharedStartPace

    pace = SharedStartPace(tmp_path / 'pace')
    clock, slept = [1000.0], []
    monkeypatch.setattr(nvidia_serial.time, 'time', lambda: clock[0])

    def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(nvidia_serial.time, 'sleep', sleep)
    starts = []
    for _ in range(4):
        pace.wait_turn()
        starts.append(clock[0])
    assert [round(b - a, 6) for a, b in zip(starts, starts[1:])] == [1.6, 1.6, 1.6]
    pace.hold_after_429()
    before = clock[0]
    pace.wait_turn()
    assert clock[0] == before + 30.0


def test_a_recovery_wait_longer_than_the_adapter_idle_clock_completes(tmp_path, monkeypatch):
    """qr55-ask-07d2913fa: the overload wait ran inside the adapter's per-request clock, which cancelled the sixth
    wait of a chain and stopped four tasks. The wait now runs outside the adapter: a wait longer than the clock
    completes, the clock keeps the product's bound, and the retry sends the original payload."""
    from tests.test_agent_eval_nvidia_recovery import OVERLOAD, SUCCESS, setup_recovery
    from workbench.agent.model import ModelRequest, OpenAICompatibleModelAdapter
    from workbench.llm.config import LLMConfig
    real_sleep = asyncio.sleep
    g, calls, waits, _ = setup_recovery(tmp_path, monkeypatch, [OVERLOAD, OVERLOAD, SUCCESS])
    ledger_wait = asyncio.sleep

    async def wall_wait(seconds):
        await ledger_wait(seconds)
        await real_sleep(0.3)

    monkeypatch.setattr(asyncio, 'sleep', wall_wait)

    async def scenario():
        with provider_tape(tmp_path / 'tape.jsonl', budget=g):
            adapter = OpenAICompatibleModelAdapter(LLMConfig(base_url=BASE, api_key='offline', model=MODEL,
                provider_id='nvidia-nemotron-free'), idle_timeout_s=0.1)
            events = [e async for e in adapter.stream(ModelRequest(messages=[{'role': 'user', 'content': 'offline'}]))]
        return adapter, events

    adapter, events = asyncio.run(scenario())
    assert events[-1].type == 'done' and len(calls) == 3 and len(set(calls)) == 1
    assert waits == list(budget.RETRY_DELAYS_S[:2]) and adapter.idle_timeout_s == 0.1
    assert not g.stopped and not g.overload_recovery.stopped and g.overload_recovery.state['retries'] == 2


def _harness_gate(**extra):
    from types import SimpleNamespace
    log = {'stops': [], 'waits': [], 'slots': 0, 'released': 0}

    async def wait_for_retry(retry):
        log['waits'].append(retry.delay_s)

    async def slot(abort_event=None):
        log['slots'] += 1

    def release():
        log['released'] += 1

    fields = dict(overload_recovery=object(), serial_coordinator=None, stop=log['stops'].append,
                  wait_for_retry=wait_for_retry, wait_for_request_slot=slot, close_request_slot=release)
    gate = SimpleNamespace(**{**fields, **extra})
    return gate, log


def _scripted_adapter(monkeypatch, attempts):
    from workbench.agent.model import OpenAICompatibleModelAdapter
    entered = []

    async def provider(adapter, request):
        script = attempts[len(entered)]
        entered.append(True)
        for step in script:
            if isinstance(step, BaseException):
                raise step
            yield step

    monkeypatch.setattr(OpenAICompatibleModelAdapter, 'stream', provider)
    return entered


def _consume(tmp_path, gate):
    from workbench.agent.model import ModelRequest, OpenAICompatibleModelAdapter
    from workbench.llm.config import LLMConfig

    async def scenario():
        with provider_tape(tmp_path / 'tape.jsonl', budget=gate):
            adapter = OpenAICompatibleModelAdapter(LLMConfig(base_url=BASE, api_key='offline', model=MODEL,
                provider_id='nvidia-nemotron-free'))
            return [e async for e in adapter.stream(ModelRequest(messages=[{'role': 'user', 'content': 'offline'}]))]

    return asyncio.run(scenario())


def test_a_retry_re_enters_the_adapter_once_per_wait_and_reports_activity_once(tmp_path, monkeypatch):
    from workbench.agent.model import ModelStreamEvent
    activity = ModelStreamEvent(type='activity', request_id='r')
    done = ModelStreamEvent(type='done', request_id='r', finish_reason='stop')
    entered = _scripted_adapter(monkeypatch, [[activity, budget.NvidiaOverloadRetry('t1', 20)],
                                              [activity, budget.NvidiaOverloadRetry('t2', 40)],
                                              [activity, ModelStreamEvent.text_delta('r', 'answer'), done]])
    gate, log = _harness_gate(serial_coordinator=object())

    events = _consume(tmp_path, gate)

    assert len(entered) == 3 and log['waits'] == [20, 40]
    assert [e.type for e in events] == ['activity', 'text_delta', 'done']
    assert log['slots'] == 1 and log['released'] == 1 and log['stops'] == []


def test_a_retry_after_public_output_stops_and_replays_nothing(tmp_path, monkeypatch):
    from workbench.agent.model import ModelStreamEvent
    entered = _scripted_adapter(monkeypatch, [[ModelStreamEvent.text_delta('r', 'partial'),
                                               budget.NvidiaOverloadRetry('t1', 20)]])
    gate, log = _harness_gate()

    with pytest.raises(budget.BudgetStop):
        _consume(tmp_path, gate)

    assert len(entered) == 1 and log['waits'] == [] and len(log['stops']) == 1
    assert 'after public output' in log['stops'][0]


def test_a_round_may_pace_its_starts_slower_but_never_faster(tmp_path, monkeypatch):
    from agent_eval import nvidia_serial

    clock = [1000.0]
    monkeypatch.setattr(nvidia_serial.time, 'time', lambda: clock[0])
    monkeypatch.setattr(nvidia_serial.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    for setting, expected in (('3', 3.0), ('0.5', 1.6), (None, 1.6)):
        if setting is None:
            monkeypatch.delenv('WORKBENCH_EVAL_MIN_START_INTERVAL_S', raising=False)
        else:
            monkeypatch.setenv('WORKBENCH_EVAL_MIN_START_INTERVAL_S', setting)
        monkeypatch.setenv('WORKBENCH_EVAL_SHARED_PACE', str(tmp_path / f'pace-{setting}'))
        pace = nvidia_serial.shared_pace()
        pace.wait_turn()
        first = clock[0]
        pace.wait_turn()
        assert round(clock[0] - first, 6) == expected
