import asyncio
import gzip
import json
import multiprocessing
from pathlib import Path
import time

import httpx
import pytest

from tests.test_agent_eval_nvidia_guard import BASE, BODY, MODEL, USAGE, available_test_storage, guard
from agent_eval.budget import BudgetStop, NvidiaFreeEndpointGuard
from agent_eval.recorder import _RecordingTransport, _Tape


def endpoint(folder, serial):
    return NvidiaFreeEndpointGuard(folder / "ledger.json", provider_id="nvidia-nemotron-free",
        base_url=BASE, model=MODEL, round_kind="dev8", shared_serial_ledger=serial)


def delay_reservation(g, pause):
    reserve = g.reserve

    def delayed(body):
        key = reserve(body)
        pause()
        return key

    g.reserve = delayed


async def submit(g, handler, *, trace=False):
    tape = _Tape(g.path.parent / "tape.jsonl", "record")
    transport = _RecordingTransport(tape, httpx.MockTransport(handler), budget=g)
    async with httpx.AsyncClient(transport=transport) as client:
        await client.post(BASE + "/chat/completions", json=BODY, extensions={"trace": object()} if trace else {})


def success():
    return httpx.Response(200, json={"choices": [], "usage": USAGE})


def child(folder, barrier, report):
    root = Path(folder)
    g = endpoint(root, root / "serial.json")
    barrier.wait(timeout=15)
    delay_reservation(g, lambda: time.sleep(0.15) if g.state["requests"] == 1 else None)

    async def send(request):
        report.put(time.time())
        await asyncio.sleep(0.03)
        return success()

    asyncio.run(submit(g, send))


def test_two_processes_time_the_transport_after_durable_registration(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    barrier, report = ctx.Barrier(2), ctx.Queue()
    workers = [ctx.Process(target=child, args=(str(tmp_path), barrier, report)) for _ in range(2)]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=20)
        assert [worker.exitcode for worker in workers] == [0, 0]
        a, b = sorted(report.get(timeout=2) for _ in workers)
        first, second = json.loads((tmp_path / "serial.json").read_bytes())["starts"]
        assert second["at"] - first["at"] >= 2
        assert b - a >= 1.99, "Pace transport entry after registration and durable writes"
        assert first["at"] <= first["transport_entered_at"] <= a <= first["dispatch_bound"]
        assert second["transport_entered_at"] >= first["dispatch_bound"] + 2
        assert json.loads((tmp_path / "ledger.json").read_bytes())["calls"] == 2
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=2)


@pytest.mark.parametrize("serial", [False, True])
@pytest.mark.parametrize("path", ["normal", "existing_trace", "direct", "slow_reply", "late_entry"])
def test_dispatch_bound_survives_restart_without_charging_response_time(tmp_path, monkeypatch, serial, path):
    ledger = tmp_path / "serial.json" if serial else None
    g, now = guard(tmp_path, monkeypatch, shared_serial_ledger=ledger)
    delay_reservation(g, lambda: now.__setitem__(0, now[0] + 0.25))
    arrivals = []

    async def enter(request):
        if not arrivals and path == "late_entry":
            now[0] += 0.5
        arrivals.append(now[0])
        await asyncio.sleep(0)
        if path == "slow_reply":
            now[0] += 30
        return success()

    if path == "direct":
        asyncio.run(g.wait_for_request_slot())
        key = g.reserve(json.dumps(BODY).encode())
        arrivals.append(now[0])
        now[0] += 0.125
        g.settle(key, USAGE)
    else:
        asyncio.run(submit(g, enter, trace=path == "existing_trace"))
    start = now[0]
    again = endpoint(tmp_path, ledger)
    asyncio.run(submit(again, enter))
    assert arrivals[1] >= arrivals[0] + 2, "Do not subtract pre-send work from the minimum interval"
    if path == "slow_reply":
        assert arrivals[1] == start, "The response delay already covers the minimum interval"
    if path == "direct":
        assert arrivals[1] >= start + 2, "Use settlement as an upper bound without a transport observer"
    assert again.state["requests"] == again.state["calls"] == 2 and not again.stopped


@pytest.mark.parametrize("cause", ["stop", "other_stop", "owner", "reservation", "request_sha256", "cancel"])
def test_delayed_admission_cannot_pass_a_stop_or_lose_the_reservation(tmp_path, monkeypatch, cause):
    monkeypatch.setenv("WORKBENCH_EVAL_SHARED_PACE", str(tmp_path / "pace"))
    g, _ = guard(tmp_path, monkeypatch, shared_serial_ledger=tmp_path / "serial.json")
    serial = g.serial_coordinator
    entered = []

    def block():
        if cause == "stop":
            g.stop("offline stop")
        elif cause == "other_stop":
            serial.pace.stop()
        elif cause != "cancel":
            with serial._change() as state:
                state["active"][cause] = "changed"

    def send(request):
        entered.append(True)
        if cause == "cancel":
            raise asyncio.CancelledError()
        return success()

    delay_reservation(g, block)
    try:
        with pytest.raises(BudgetStop):
            asyncio.run(submit(g, send))
        assert entered == ([True] if cause == "cancel" else [])
        assert g.stopped and g.state["requests"] == len(g.state["reservations"]) == 1
        assert g.state["calls"] == 0 and not g.state["charges"]
        row = json.loads((tmp_path / "tape.jsonl").read_bytes())
        assert row["sent"] == (cause == "cancel")
        assert row["send_status"] == ("unconfirmed" if cause == "cancel" else "not_sent")
    finally:
        g.close_request_slot()


def test_binding_a_serial_ledger_still_honors_the_existing_round_clock(tmp_path, monkeypatch):
    g, now = guard(tmp_path, monkeypatch)
    first = g.reserve(json.dumps(BODY).encode())
    now[0] += 0.5
    g.settle(first, USAGE)
    again = endpoint(tmp_path, tmp_path / "serial.json")
    arrivals = []

    def send(request):
        arrivals.append(now[0])
        return success()

    asyncio.run(submit(again, send))
    assert arrivals == [1002.5], "Retain the later start bound when binding a coordinator"


@pytest.mark.parametrize("delay", ["normal", "throttle", "long_interval", "superseded"])
def test_cross_lane_dispatch_refreshes_the_claim_without_shortening_a_429(tmp_path, monkeypatch, delay):
    monkeypatch.setenv("WORKBENCH_EVAL_SHARED_PACE", str(tmp_path / "pace"))
    if delay == "long_interval":
        monkeypatch.setenv("WORKBENCH_EVAL_MIN_START_INTERVAL_S", "75")
    g, now = guard(tmp_path / "a", monkeypatch, shared_serial_ledger=tmp_path / "a.json")
    pace = g.serial_coordinator.pace
    starts = []

    def before():
        now[0] += 0.75
        if delay in ("throttle", "long_interval"):
            pace.hold_after_429()
        if delay == "superseded":
            pace.wait_turn()
            starts.append(now[0])

    def send(request):
        starts.append(now[0])
        return success()

    delay_reservation(g, before)
    asyncio.run(submit(g, send))
    asyncio.run(submit(endpoint(tmp_path / "b", tmp_path / "b.json"), send))
    if delay in ("throttle", "long_interval"):
        assert starts[0] >= 1030.75
    assert all(b >= a + pace.min_interval_s for a, b in zip(starts, starts[1:]))
    assert len(g.serial_coordinator.state["starts"]) == 1


def test_lease_only_users_bound_an_unobserved_start_by_release(tmp_path, monkeypatch):
    from agent_eval.nvidia_serial import NvidiaSerialCoordinator

    monkeypatch.setenv("WORKBENCH_EVAL_SHARED_PACE", str(tmp_path / "pace"))
    g, now = guard(tmp_path, monkeypatch, shared_serial_ledger=tmp_path / "serial.json")
    starts = []
    for coordinator in (g.serial_coordinator, NvidiaSerialCoordinator(tmp_path / "serial.json"),
                        NvidiaSerialCoordinator(tmp_path / "other.json")):
        asyncio.run(coordinator.acquire())
        try:
            coordinator.record_start(reservation=str(len(starts)), round_ledger="mock", request_sha256="mock")
            now[0] += 0.25 if len(starts) < 2 else 0
            starts.append(now[0])
        finally:
            coordinator.release()
    assert starts[1] >= starts[0] + 2.25
    assert starts[2] >= starts[1] + coordinator.pace.min_interval_s


@pytest.mark.parametrize("mismatch", [False, True])
def test_dispatch_report_distinguishes_audited_entry_from_registration(tmp_path, mismatch):
    from tests.test_dispatch_timing import panel
    from agent_eval.prefix_stability import dispatch_report

    panel(tmp_path)
    serial = tmp_path / "shared-serial.json"
    state = json.loads(serial.read_bytes())
    tape = next(tmp_path.rglob("provider_tape.jsonl.gz"))
    with gzip.open(tape, "rt") as stream:
        rows = [json.loads(line) for line in stream]
    with gzip.open(tape, "wt") as stream:
        for entry, row in zip(state["starts"], rows, strict=True):
            entry["transport_entered_at"] = entry["at"] + 0.5
            row["transport_entered_at"] = entry["transport_entered_at"] + (0.25 if mismatch else 0)
            print(json.dumps(row), file=stream)
    serial.write_text(json.dumps(state))
    if mismatch:
        with pytest.raises(ValueError, match="registration"):
            dispatch_report(tmp_path)
    else:
        result = dispatch_report(tmp_path)
        assert result["sums_s"]["registration_wait"] == 9
        assert result["sums_s"]["rate_limited"] == 0.5
        assert result["median_s"]["first_activity"] == 0.5


@pytest.mark.parametrize("cause", ["delay", "stop"])
def test_recovery_journal_rechecks_an_independent_checkpoint_after_sync(tmp_path, monkeypatch, cause):
    from agent_eval.recovery import RecoveryGuard, RecoveryJournal
    from tests.test_v192_eval_pilot import CONFIG, record_exchange

    journal = RecoveryJournal.create(tmp_path / "journal", {}, source_kind="independent_mock")
    now = [1000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(time, "sleep", lambda delay: now.__setitem__(0, now[0] + delay))
    entries = []

    def handle(request):
        entries.append(now[0])
        return success()

    def step(name):
        g = RecoveryGuard(journal, name, CONFIG)
        send = g.before_transport_send

        def after_checkpoint(key):
            send(key)
            if not entries:
                now[0] += 0.25
                if cause == "stop":
                    journal.block("offline stop", name)

        g.before_transport_send = after_checkpoint
        asyncio.run(record_exchange(g, g.directory / "provider_tape.jsonl", handle))

    first, second = list(journal.position_limits)[:2]
    if cause == "stop":
        with pytest.raises(BudgetStop):
            step(first)
        assert entries == []
    else:
        step(first)
        step(second)
        assert entries == [1000.25, 1000.25 + journal.minimum_interval]
        assert journal.summary()["real_requests"] == 0
        assert journal.summary()["sent_boundaries"] == 2
