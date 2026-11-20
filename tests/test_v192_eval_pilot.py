"""Four-position admissions and the frozen request-timing comparator, without network."""
import asyncio
from dataclasses import replace
import hashlib
import json
import multiprocessing
import statistics

import httpx
import pytest

from agent_eval.budget import BudgetStop, NVIDIA_BASE_URL, NVIDIA_MODEL, NVIDIA_PROVIDER_ID
from agent_eval import pilot
from agent_eval.recorder import _RecordingTransport, _Tape
from agent_eval_v192_pilot import baseline, summarize_rows
from agent_eval_v192_sentinel import DEFAULT_SOURCE
from workbench.llm.config import LLMConfig


CONFIG = LLMConfig(NVIDIA_BASE_URL, "fixture", NVIDIA_MODEL, provider_id=NVIDIA_PROVIDER_ID,
                   reasoning_efforts=("none", "high"), reasoning_effort="high")
BODY = json.dumps({"model": NVIDIA_MODEL, "reasoning_effort": "high", "max_tokens": 64}).encode()
USAGE = {"prompt_tokens": 22, "completion_tokens": 3}


def _guard(root, name):
    return pilot.PilotGuard(root, name, config=CONFIG)


def _worker(root, name, barrier):
    def reply(request):
        # Each child is inside its own HTTP transport until all four arrive.
        barrier.wait(25)
        return httpx.Response(200, json={"usage": USAGE})
    async def run():
        g = _guard(root, name)
        g.campaign.wait_for_cohort(name)
        async with _RecordingTransport(_Tape(g.path.parent / "provider_tape.jsonl", "record"),
                                      httpx.MockTransport(reply), budget=g) as transport:
            await transport.handle_async_request(httpx.Request("POST", NVIDIA_BASE_URL + "/chat/completions",
                content=BODY, headers={"Authorization": "Bearer fixture"}))
    asyncio.run(run())


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_EVAL_SHARED_PACE", str(tmp_path / "pace"))
    monkeypatch.setenv("WORKBENCH_EVAL_MIN_START_INTERVAL_S", "2")
    monkeypatch.delenv("WORKBENCH_EVAL_ACCEPT_UNKNOWN_USAGE", raising=False)
    c = pilot.PilotCampaign.create(tmp_path)
    return c


def test_four_independent_processes_overlap_with_one_pace(campaign):
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(4)
    workers = [ctx.Process(target=_worker, args=(campaign.root, name, barrier)) for name in pilot.POSITIONS]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(35)
        assert worker.exitcode == 0
    s = campaign.state
    starts = sorted(v["admitted_at"] for v in s["attempts"].values())
    assert len(starts) == 4
    assert all(right - left >= 2 for left, right in zip(starts, starts[1:]))
    assert len(s["workers"]) == s["peak_inflight"] == 4
    assert set(s["ready"]) == set(pilot.POSITIONS)
    assert not s["stopped"]
    assert all(v["outcome"] == "known_usage" and v["usage"] == USAGE for v in s["attempts"].values())
    from agent_eval_v192_pilot import report
    result = report(campaign.root)
    assert result["max_recorded_http_overlap"] == result["max_transport_dispatches_per_60s"] == 4


def test_unknown_stops_waiters_preserves_active_and_accepts_known_peer(campaign):
    a, b, c = [_guard(campaign.root, n) for n in list(pilot.POSITIONS)[:3]]
    for guard in (a, b):
        asyncio.run(guard.wait_for_request_slot())
    ka, kb = a.reserve(BODY), b.reserve(BODY)
    with pytest.raises(BudgetStop, match="usage"):
        a.settle(ka, None)
    with pytest.raises(BudgetStop, match="usage"):
        asyncio.run(c.wait_for_request_slot())
    assert ka in a.state["reservations"] and kb in b.state["reservations"]
    assert campaign.state["active_at_stop"] == [ka, kb]
    b.settle(kb, USAGE)
    assert campaign.state["attempts"][kb]["outcome"] == "known_usage"
    assert campaign.state["attempts"][ka]["outcome"] == "unsettled"
    assert len(campaign.state["attempts"]) == 2
    with pytest.raises((BudgetStop, ValueError)):
        _guard(campaign.root, next(iter(pilot.POSITIONS)))
    assert campaign.state["attempts"][ka]["request_sha256"] == hashlib.sha256(BODY).hexdigest()


@pytest.mark.parametrize("setting,value", [
    ("WORKBENCH_EVAL_ACCEPT_UNKNOWN_USAGE", "1"), ("WORKBENCH_EVAL_SHARED_PACE", "other"),
    ("WORKBENCH_EVAL_MIN_START_INTERVAL_S", "1.6"), ("WORKBENCH_EVAL_MIN_START_INTERVAL_S", "nan"),
])
def test_configuration_drift_blocks_before_start(campaign, monkeypatch, setting, value):
    monkeypatch.setenv(setting, value)
    with pytest.raises(ValueError):
        _guard(campaign.root, next(iter(pilot.POSITIONS)))
    assert not campaign.state["attempts"]


def test_wrong_provider_and_duplicate_worker_do_not_take_over(campaign):
    name = next(iter(pilot.POSITIONS))
    with pytest.raises(ValueError):
        pilot.PilotGuard(campaign.root, name, config=replace(CONFIG, model="other"))
    first = _guard(campaign.root, name)
    asyncio.run(first.wait_for_request_slot())
    key = first.reserve(BODY)
    with pytest.raises(BudgetStop, match="already"):
        _guard(campaign.root, name)
    assert campaign.state["stopped"] and key in first.state["reservations"]


def test_accounted_429_and_unknown_429_are_different(campaign):
    name = next(iter(pilot.POSITIONS))
    guard = _guard(campaign.root, name)
    request = httpx.Request("POST", NVIDIA_BASE_URL + "/chat/completions", content=BODY,
                            headers={"Authorization": "Bearer fixture"})
    async def exchange(payload):
        tape = _Tape(campaign.root / "test-tape.jsonl", "record")
        inner = httpx.MockTransport(lambda request: httpx.Response(429, json=payload))
        async with _RecordingTransport(tape, inner, budget=guard) as transport:
            await transport.handle_async_request(request)
    asyncio.run(exchange({"usage": USAGE}))
    assert not campaign.state["stopped"]
    known, = campaign.state["attempts"].values()
    assert known["outcome"] == "known_usage" and known["http_status"] == 429
    assert float((campaign.root / "pace").read_text()) >= known["admitted_at"] + 29
    # Expire the local mock's cooldown without making another real-time 30s wait.
    (campaign.root / "pace").write_text("0")
    with pytest.raises(BudgetStop, match="429"):
        asyncio.run(exchange({"status": 429, "title": "Too Many Requests"}))
    attempts = list(campaign.state["attempts"].values())
    assert attempts[1]["outcome"] == "unsettled" and attempts[1]["http_status"] == 429
    assert len(guard.state["reservations"]) == 1
    assert len((campaign.root / "test-tape.jsonl").read_text().splitlines()) == 2


@pytest.mark.parametrize("failure,sent", [(httpx.ConnectError, False), (httpx.ReadError, True)])
def test_taped_connection_failure_accounting(campaign, failure, sent):
    name = next(iter(pilot.POSITIONS))
    guard = _guard(campaign.root, name)
    def fail(request):
        raise failure("fixture", request=request)
    async def exchange():
        tape = _Tape(campaign.root / "test-tape.jsonl", "record")
        async with _RecordingTransport(tape, httpx.MockTransport(fail), budget=guard) as transport:
            await transport.handle_async_request(httpx.Request("POST", NVIDIA_BASE_URL + "/chat/completions",
                content=BODY, headers={"Authorization": "Bearer fixture"}))
    with pytest.raises(BudgetStop if sent else failure):
        asyncio.run(exchange())
    row = json.loads((campaign.root / "test-tape.jsonl").read_text())
    assert row["sent"] is sent and row["usage"] is None
    item = campaign.state["attempts"][row["budget_reservation"]]
    assert item["transport_error"] == failure.__name__
    assert item["outcome"] == ("unsettled" if sent else "not_sent")
    assert campaign.state["stopped"] is sent
    assert bool(guard.state["reservations"]) is sent
    assert float((campaign.root / "pace").read_text()) >= item["admitted_at"] + 29


def test_joined_latency_keeps_both_clocks_and_attempt_denominator():
    rows = [dict(at=50.0, elapsed_s=73.0, status=200, usage=USAGE,
                 request_sha256="a", budget_reservation="one"),
            dict(at=130.0, elapsed_s=12.0, status=429, usage=None,
                 request_sha256="b", budget_reservation="two")]
    starts = {"one": {"request_sha256": "a", "admitted_at": 110.0},
              "two": {"request_sha256": "b", "admitted_at": 137.0}}
    stats = summarize_rows(rows, starts)
    assert stats["completed_200"] == 1 and stats["attempts"] == 2 and stats["http_429"] == 1
    assert stats["e2e_s"] == [73.0] and stats["post_admission_s"] == [13.0]
    assert stats["unknown_usage"] == 1
    starts["one"]["request_sha256"] = "b"
    with pytest.raises(ValueError, match="identity"):
        summarize_rows(rows, starts)
    del starts["one"]
    with pytest.raises(ValueError, match="identity"):
        summarize_rows(rows, starts)


@pytest.mark.skipif(not DEFAULT_SOURCE.exists(), reason="frozen local sentinel archive is required")
def test_four_archived_serial_positions_and_pacing_adjustment():
    reference = baseline(DEFAULT_SOURCE)
    assert list(reference["positions"]) == list(pilot.POSITIONS)
    assert [p["metrics"]["attempts"] for p in reference["positions"].values()] == [16, 15, 25, 15]
    assert reference["pooled"]["attempts"] == 71 and reference["pooled"]["http_429"] == 0
    assert statistics.median(reference["pooled"]["e2e_s"]) == pytest.approx(73.056)
    assert statistics.median(reference["exact_ask"]["post_admission_s"]) < 20
    assert reference["positions"]["panel_fe.specific.r1"]["metrics"]["post_admission_s"] == []
    assert len(reference["pooled"]["post_admission_s"]) == 56


def test_report_pairs_the_same_serial_hook_and_retains_campaign_gate(campaign):
    from agent_eval_v192_pilot import report
    name = next(iter(pilot.POSITIONS))
    guard = _guard(campaign.root, name)
    async def exchange():
        tape = _Tape(guard.path.parent / "provider_tape.jsonl", "record")
        inner = httpx.MockTransport(lambda _: httpx.Response(200, json={"usage": USAGE}))
        async with _RecordingTransport(tape, inner, budget=guard) as transport:
            await transport.handle_async_request(httpx.Request("POST", NVIDIA_BASE_URL + "/chat/completions",
                content=BODY, headers={"Authorization": "Bearer fixture"}))
    asyncio.run(exchange())
    result = report(campaign.root)
    row = json.loads((guard.path.parent / "provider_tape.jsonl").read_text())
    local = guard.serial_coordinator.state["starts"][0]
    p = result["positions"][name]
    end = row["at"] + row["elapsed_s"]
    assert p["metrics"]["post_admission_s"] == pytest.approx([end - local["at"]], abs=0.001)
    key = row["budget_reservation"]
    assert p["post_campaign_admission_s"] == pytest.approx([end - campaign.state["attempts"][key]["admitted_at"]], abs=0.001)
    assert result["max_recorded_http_overlap"] == 1
    assert result["pooled"]["attempts"] == 1


@pytest.mark.skipif(not DEFAULT_SOURCE.exists(), reason="frozen local sentinel archive is required")
def test_censored_pilot_never_produces_an_eight_position_decision(campaign):
    from agent_eval_v192_pilot import comparison, report
    reference = baseline(DEFAULT_SOURCE)
    outcome = comparison(reference, report(campaign.root))
    assert outcome["assessment"] == "insufficient_evidence"
    assert outcome["historical"]["pooled"]["attempts"] == 71
    assert outcome["candidate"]["pooled"]["attempts"] == 0


def test_candidate_identity_and_scope_are_rechecked_before_a_worker_can_run(campaign, monkeypatch):
    import agent_eval_v192_pilot as driver
    name = next(iter(pilot.POSITIONS))
    monkeypatch.setattr(driver, "ROUND_PARENT", campaign.root.parent)
    outside = campaign.root.parent / "v192-a02-forged"
    outside.mkdir()
    with pytest.raises(ValueError, match="preflight"):
        driver.verify_worker_scope(outside, DEFAULT_SOURCE, name)
    assert not (outside / "tasks").exists()


def test_stop_after_admission_before_dispatch_does_not_send_or_erase_unknown(campaign):
    first_name, peer_name = list(pilot.POSITIONS)[:2]
    first, peer = _guard(campaign.root, first_name), _guard(campaign.root, peer_name)
    asyncio.run(first.wait_for_request_slot())
    asyncio.run(peer.wait_for_request_slot())
    first_key, peer_key = first.reserve(BODY), peer.reserve(BODY)
    with pytest.raises(BudgetStop):
        first.settle(first_key, None)
    with pytest.raises(BudgetStop, match="usage"):
        peer.before_transport_send(peer_key)
    assert campaign.state["attempts"][peer_key]["outcome"] == "cancelled_before_send"
    assert campaign.state["attempts"][first_key]["outcome"] == "unsettled"
    assert peer_key not in peer.state["reservations"] and first_key in first.state["reservations"]


def test_other_host_cannot_use_secrets_or_a_reservation(campaign):
    name = next(iter(pilot.POSITIONS))
    guard = _guard(campaign.root, name)
    def no_call(request):
        pytest.fail("unauthorized dispatch")
    async def exchange():
        async with _RecordingTransport(_Tape(campaign.root / "raw.jsonl", "record"),
                                      httpx.MockTransport(no_call), budget=guard) as transport:
            await transport.handle_async_request(httpx.Request("POST", "https://other.invalid/v1/chat/completions",
                content=BODY, headers={"Authorization": "Bearer fixture"}))
    with pytest.raises(BudgetStop, match="authorized endpoint"):
        asyncio.run(exchange())
    assert not campaign.state["attempts"] and not (campaign.root / "raw.jsonl").exists()


@pytest.mark.skipif(not (DEFAULT_SOURCE.parents[2] / "eval-v191-frozen").exists(), reason="frozen product checkout required")
def test_real_driver_proves_frozen_product_and_selected_eval_modules():
    import os
    import subprocess
    import sys
    from agent_eval_v192_sentinel import ROOT
    output = subprocess.check_output([sys.executable, str(ROOT / "scripts/agent_eval_v192_pilot.py"), "inspect-runtime"],
                                     cwd=ROOT, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, text=True)
    receipt = json.loads(output)
    assert receipt["product_commit"] == "de0dfba3bf3b3c4f92ffa75a43444e5decc4da98"
    assert receipt["product_backend_tree"] == "85a3bd073a3f18d4e2faf693aee8e129c98c9e00"
    assert receipt["modules"]["agent_eval.runner"]["checkout"] == "frozen"
    assert receipt["modules"]["workbench.llm.client"]["checkout"] == "frozen"
    assert receipt["modules"]["agent_eval.recorder"]["checkout"] == "AE"
    assert receipt["modules"]["agent_eval.pilot"]["checkout"] == "AE"
    assert all(m["sha256"] for m in receipt["modules"].values())
    dylibs = [m for m in receipt["native_artifacts"].values() if "frozen_macho" in m]
    assert all(m["frozen_macho"] == m["archive_macho"] for m in dylibs)


def test_archived_tape_retains_receipt_identity_metrics_and_storage_bytes(campaign, tmp_path):
    import gzip
    from agent_eval_v192_pilot import report
    name = next(iter(pilot.POSITIONS))
    guard = _guard(campaign.root, name)
    tape = guard.path.parent / "provider_tape.jsonl"
    async def exchange():
        inner = httpx.MockTransport(lambda _: httpx.Response(200, json={"usage": USAGE}))
        async with _RecordingTransport(_Tape(tape, "record"), inner, budget=guard) as transport:
            await transport.handle_async_request(httpx.Request("POST", NVIDIA_BASE_URL + "/chat/completions",
                content=BODY, headers={"Authorization": "Bearer fixture"}))
    asyncio.run(exchange())
    before = report(campaign.root)
    source = tape.read_bytes()
    compact = tape.with_suffix(".jsonl.gz")
    compact.write_bytes(gzip.compress(source, mtime=0))
    with pytest.raises(ValueError, match="one tape"):
        report(campaign.root)
    tape.rename(tmp_path / "retained-original.fixture")
    after = report(campaign.root)
    p = after["positions"][name]
    assert p["tape_sha256"] == hashlib.sha256(source).hexdigest() == before["positions"][name]["tape_sha256"]
    assert p["tape_stored_bytes"] == compact.stat().st_size < len(source)
    assert p["tape_stored_sha256"] == hashlib.sha256(compact.read_bytes()).hexdigest()
    assert p["tape_content_bytes"] == len(source)
    for key in ("pooled", "accounting", "peak_inflight", "max_recorded_http_overlap",
                "max_transport_dispatches_per_60s", "admitted_without_tape", "still_unsettled"):
        assert after[key] == before[key]
    assert before["positions"][name]["metrics"] == p["metrics"]


def _exit_after_one_admission(root, name):
    import os
    g = _guard(root, name)
    asyncio.run(g.wait_for_request_slot())
    g.reserve(BODY)
    os._exit(73)


def test_abrupt_separate_process_retains_unknown_without_fabricating_completion(campaign, monkeypatch):
    from agent_eval_v192_pilot import DEFAULT_SOURCE, launch, report
    name = next(iter(pilot.POSITIONS))
    child = multiprocessing.get_context("spawn").Process(target=_exit_after_one_admission, args=(campaign.root, name))
    child.start()
    child.join(15)
    assert child.exitcode == 73
    before = campaign.path.read_bytes()
    snapshot = report(campaign.root)
    assert snapshot["accounting"]["admitted"] == snapshot["accounting"]["unknown_usage"] == 1
    assert snapshot["accounting"]["known_usage"] == snapshot["pooled"]["attempts"] == 0
    assert snapshot["positions"][name]["accounting"]["unsettled_reservations"] == snapshot["still_unsettled"]
    assert snapshot["positions"][name]["status"] == "no_terminal_record"
    assert not (campaign.root / "result.json").exists() and campaign.path.read_bytes() == before
    monkeypatch.setattr("agent_eval_v192_pilot.preflight", lambda *_: pytest.fail("dead run reached live admission"))
    with pytest.raises(FileExistsError):
        launch(campaign.root, DEFAULT_SOURCE, "synthetic")
    assert campaign.path.read_bytes() == before
    with pytest.raises(BudgetStop, match="already"):
        _guard(campaign.root, name)
    assert campaign.state["active_at_stop"] == snapshot["still_unsettled"]


def test_surviving_worker_stops_after_its_real_launcher_exits(tmp_path):
    import subprocess
    import sys
    import time
    from pathlib import Path
    # Both processes are synthetic. No transport is created and no sockets are opened.
    survivor = """
import os, sys, time
from pathlib import Path
from agent_eval.pilot import PilotCampaign, POSITIONS
from agent_eval.budget import BudgetStop
root = Path(sys.argv[1])
campaign = PilotCampaign(root)
name = next(iter(POSITIONS))
campaign.claim(name)
campaign.admit(name, 'previously-admitted', 'a' * 64)
(root / 'armed').touch()
deadline = time.monotonic() + 10
while os.getppid() == campaign.state['launcher_pid'] and time.monotonic() < deadline:
    time.sleep(0.01)
try:
    campaign.assert_open()
except BudgetStop as exc:
    (root / 'observed-stop').write_text(str(exc))
"""
    launcher = """
import os, sys, subprocess, time
from pathlib import Path
from agent_eval.pilot import PilotCampaign
root = Path(sys.argv[1])
PilotCampaign.create(root, bind_launcher=True)
with (root / 'fixture-output').open('w') as output:
    subprocess.Popen([sys.executable, '-c', sys.argv[2], str(root)], stdout=output, stderr=output,
                     stdin=subprocess.DEVNULL)
deadline = time.monotonic() + 10
while not (root / 'armed').exists() and time.monotonic() < deadline:
    time.sleep(0.01)
os._exit(74)
"""
    ended = subprocess.run([sys.executable, "-c", launcher, str(tmp_path), survivor], timeout=18,
                           cwd=Path(__file__).resolve().parents[1], capture_output=True)
    assert ended.returncode == 74, ended.stderr
    deadline = time.monotonic() + 12
    while not (tmp_path / "observed-stop").is_file() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert "launcher" in (tmp_path / "observed-stop").read_text()
    state = pilot.PilotCampaign(tmp_path).state
    assert state["stopped"] and state["active_at_stop"] == ["previously-admitted"]
    assert not (tmp_path / "result.json").exists()


def test_original_launcher_records_observed_process_exit_without_creating_task_receipt(tmp_path):
    import os
    import subprocess
    import sys
    from agent_eval_v192_pilot import report
    c = pilot.PilotCampaign.create(tmp_path, bind_launcher=True)
    child = subprocess.Popen([sys.executable, "-c", "import os; os._exit(73)"])
    rc = child.wait(timeout=10)
    c.observe_worker_exit(next(iter(pilot.POSITIONS)), child.pid, rc)
    snap = report(tmp_path)
    name = next(iter(pilot.POSITIONS))
    receipt = snap["worker_exits"][name]
    assert receipt["pid"] == child.pid and receipt["returncode"] == 73
    assert snap["stopped"] and snap["positions"][name]["status"] == "no_terminal_record"
    assert not (tmp_path / "result.json").exists()
    assert c.state["launcher_pid"] == os.getpid()
