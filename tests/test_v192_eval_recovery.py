"""A separate receiving process observes every mock delivery across real process loss."""
import asyncio
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx
import pytest

from agent_eval.budget import BudgetStop, NVIDIA_MODEL
from agent_eval.pilot import POSITIONS
from agent_eval.recovery import RecoveryGuard, RecoveryJournal, retry_delay
from tests.test_v192_eval_pilot import CONFIG, record_exchange
from agent_eval_v192_recover import launch_agent, replay_failure

TASK = next(iter(POSITIONS))
BODY = b'{"model":"mock","messages":[{"content":"private fixture text"}]}'
BODY_SHA = hashlib.sha256(BODY).hexdigest()
USAGE = {"prompt_tokens": 12, "completion_tokens": 3}
ROOT = Path(__file__).resolve().parents[1]


def wait_for(path, timeout=15):
    deadline = time.monotonic() + timeout
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(.02)
    assert path.exists(), path


def child(code, *args):
    return subprocess.Popen([sys.executable, "-c", code, *map(str, args)], cwd=ROOT,
                            env={**os.environ, "PYTHONPATH": str(ROOT / "scripts") + os.pathsep + str(ROOT / "backend")})


SERVICE = """
import json, pathlib, sys, time
root = pathlib.Path(sys.argv[1])
seen = []
while not (root / 'shutdown').exists():
    for message in sorted(root.glob('deliver-*')):
        if message.name not in seen:
            seen.append(message.name)
            with (root / 'mock-count.jsonl').open('a') as f:
                f.write(json.dumps({'delivery': message.name, 'body_sha256': message.read_text()}) + '\\n')
            (root / ('ack-' + message.name)).touch()
    time.sleep(.01)
"""

WORKER = """
import asyncio, hashlib, json, os, sys, time
from pathlib import Path
import httpx
from agent_eval.recovery import RecoveryJournal, RecoveryGuard
from agent_eval.pilot import POSITIONS
from agent_eval.budget import BudgetStop, NVIDIA_BASE_URL, NVIDIA_PROVIDER_ID, NVIDIA_MODEL
from agent_eval.recorder import _Tape, _RecordingTransport
from workbench.llm.config import LLMConfig
root, cut = Path(sys.argv[1]), sys.argv[2]
journal = RecoveryJournal(root)
name = next(iter(POSITIONS))
config = LLMConfig(NVIDIA_BASE_URL, "fake", NVIDIA_MODEL, provider_id=NVIDIA_PROVIDER_ID,
                   reasoning_efforts=("none","high"), reasoning_effort="high")
body = json.dumps({"model":NVIDIA_MODEL,"reasoning_effort":"high","max_tokens":32,
                   "messages":[{"role":"user","content":"private fixture text"}]}).encode()
def hang(marker):
    (root / ('cut-' + marker)).touch()
    while True: time.sleep(1)
with journal.owner():
    if not journal.reconcile():
        sys.exit(86)
    if journal.completed(name):
        sys.exit(0)
    guard = RecoveryGuard(journal, name, config)
    original = guard.before_transport_send
    def before(key):
        if cut == 'before_send': hang(cut)
        original(key)
    guard.before_transport_send = before
    original_settle = guard.settle
    def settle(key, usage):
        if cut == 'after_receipt': hang(cut)
        original_settle(key, usage)
    guard.settle = settle
    def provider(request):
        message = root / ('deliver-' + str(os.getpid()))
        message.write_text(hashlib.sha256(request.content).hexdigest())
        while not (root / ('ack-' + message.name)).exists(): time.sleep(.01)
        if cut == 'after_send': hang(cut)
        return httpx.Response(200, json={'usage':{'prompt_tokens':12,'completion_tokens':3}})
    async def exchange():
        path = journal.directory(name) / 'provider_tape.jsonl'
        async with _RecordingTransport(_Tape(path, 'record'), httpx.MockTransport(provider), budget=guard) as transport:
            response = await transport.handle_async_request(httpx.Request('POST', NVIDIA_BASE_URL + '/chat/completions',
                headers={'Authorization':'Bearer fake'},content=body))
            assert response.status_code == 200
    asyncio.run(exchange())
    d = journal.directory(name)
    (d / 'record.json').write_text('{"status":"ran"}')
    (d / 'score.json').write_text('{"grader":"fixture"}')
    journal.terminal(name, 'ran', scored=True)
"""


@pytest.mark.parametrize("cut,initial,expected,unknown", [
    ("before_send", 0, 1, 0), ("after_send", 1, 1, 1), ("after_receipt", 1, 1, 0),
])
def test_receiver_count_at_three_process_cuts(tmp_path, cut, initial, expected, unknown):
    evidence = os.environ.get("WORKBENCH_A02_OFFLINE_CUT_ROOT")
    root = Path(evidence) / cut if evidence else tmp_path / "round"
    journal = RecoveryJournal.create(root, {"candidate": "fixture"}, source_kind="independent_mock")
    fake = child(SERVICE, root)
    proc = child(WORKER, root, cut)
    try:
        wait_for(root / ("cut-" + cut))
        proc.kill()
        assert proc.wait(timeout=5) < 0
        def deliveries():
            path = root / "mock-count.jsonl"
            return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        assert len(deliveries()) == initial
        for _ in range(2):
            resumed = child(WORKER, root, "none")
            assert resumed.wait(timeout=15) == (86 if unknown else 0)
        assert len(deliveries()) == expected
        state = journal.summary()
        assert state["unknown_requests"] == unknown
        assert state["scored_positions"] == (0 if unknown else 1)
        assert state["real_requests"] == 0
        if unknown:
            bundle = journal.failures()[0]
            replay = replay_failure(root, bundle["id"], root / "replays/manual" if evidence else tmp_path / "replay")
            assert replay["reproduced"] and replay["first_divergence"]["observed"] == "sent_without_receipt"
            assert replay["real_calls_for_fix"] == 0
            assert "private fixture" not in json.dumps(bundle) + json.dumps(replay)
        if evidence:
            proof = {"source": "separate_mock_receiver", "cut": cut, "os_exit": proc.returncode,
                     "deliveries_before_restart": initial, "deliveries_after_two_restarts": deliveries(),
                     "unknown_usage": unknown, "scored_positions": state["scored_positions"],
                     "real_calls": state["real_requests"], "candidate": subprocess.check_output(
                         ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                     "protocol_sha256": hashlib.sha256((ROOT / "scripts/agent_eval/recovery.py").read_bytes()).hexdigest()}
            (root / "cut-proof.json").write_text(json.dumps(proof, sort_keys=True) + "\n")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        (root / "shutdown").touch()
        fake.wait(timeout=5)


def test_retry_after_honors_floor_caps_and_jitter():
    assert retry_delay("7", 1, now=100, jitter=.5) >= 7
    assert retry_delay("Thu, 01 Jan 1970 00:02:00 GMT", 2, now=100, jitter=.1) >= 20
    assert retry_delay(None, 2, now=100, jitter=.1) < retry_delay(None, 2, now=100, jitter=.9)
    with pytest.raises(ValueError):
        retry_delay("121", 1, now=100, jitter=0)
    with pytest.raises(ValueError):
        retry_delay("1", 3, now=100, jitter=0)


def test_host_job_is_one_shot_without_credentials_or_pty(tmp_path):
    p = launch_agent(tmp_path, "a"*40, "start")
    assert p["RunAtLoad"] and not p["KeepAlive"]
    assert p["ProgramArguments"][-1] == "a"*40
    assert "EnvironmentVariables" not in p and p["StandardOutPath"].startswith(str(tmp_path))


def _request_body():
    return json.dumps({"model": NVIDIA_MODEL, "reasoning_effort": "high", "max_tokens": 32}).encode()


def test_request_body_change_unknown_and_scored_file_drift_never_reach_sender(tmp_path):
    config = replace(CONFIG, api_key="fake")
    root = tmp_path / "changed"
    j = RecoveryJournal.create(root, {"candidate": "fixture"}, source_kind="independent_mock")
    g = RecoveryGuard(j, TASK, config)
    body = _request_body()
    def step(guard, content):
        return record_exchange(guard, j.directory(TASK) / "provider_tape.jsonl",
                               lambda _: httpx.Response(200, json={"usage": USAGE}), body=content, key="fake")
    asyncio.run(step(g, body))
    with j.owner():
        assert j.reconcile()
    changed = body.replace(b"32", b"31")
    with pytest.raises(BudgetStop):
        asyncio.run(step(RecoveryGuard(j, TASK, config), changed))
    cut = next(iter(j.failures()))
    result = replay_failure(root, cut["id"], tmp_path / "repeat")
    assert result["reproduced"] and result["first_divergence"]["observed"] == "checkpoint_request_divergence"
    assert j.summary()["sent_boundaries"] == 1 and j.summary()["unknown_requests"] == 0


@pytest.mark.parametrize("case", ["swap", "replace", "truncated", "extra", "gzip_resume"])
def test_resume_verifies_order_and_one_appendable_receipt_prefix(tmp_path, monkeypatch, case):
    import gzip
    from types import SimpleNamespace
    from agent_eval import recovery
    journal = RecoveryJournal.create(tmp_path / "retry", {}, source_kind="independent_mock")
    path = journal.directory(TASK) / "provider_tape.jsonl"
    config = replace(CONFIG, api_key="fake")
    sent = []
    clock = [time.time()]

    def respond(request):
        sent.append(request.content)
        return httpx.Response(429 if len(sent) == 1 else 200, json={"usage": USAGE})

    def exchange(guard):
        return asyncio.run(record_exchange(guard, path, respond, body=_request_body(), key="fake")).status_code

    monkeypatch.setattr(recovery, "time", SimpleNamespace(time=lambda: clock[0]))
    with journal.owner():
        guard = RecoveryGuard(journal, TASK, config)
        assert exchange(guard) == 429
        clock[0] += 180
        if case == "gzip_resume":
            compressed = path.with_suffix(".jsonl.gz")
            original = gzip.compress(path.read_bytes())
            compressed.write_bytes(original)
            path.unlink()
            assert journal.reconcile()
            guard = RecoveryGuard(journal, TASK, config)
            assert exchange(guard) == 429 and len(sent) == 1
            assert exchange(guard) == 200
            assert not path.exists() and compressed.read_bytes().startswith(original)
            assert journal.reconcile()
            guard = RecoveryGuard(journal, TASK, config)
            assert [exchange(guard), exchange(guard)] == [429, 200]
            assert not guard.remaining and len(sent) == 2
            return
        assert exchange(guard) == 200 and journal.reconcile()
        first, second = path.read_bytes().splitlines(keepends=True)
        if case == "swap":
            path.write_bytes(second + first)
            assert not journal.reconcile()
        else:
            guard = RecoveryGuard(journal, TASK, config)
            if case == "replace":
                altered = dict(json.loads(first), status=200)
                path.write_bytes(json.dumps(altered).encode() + b"\n" + second)
            elif case == "truncated":
                path.write_bytes(first)
            else:
                path.write_bytes(first + second + second)
            with pytest.raises(BudgetStop):
                exchange(guard)
                exchange(guard)
        assert journal.state["blocked"] == "receipt_mismatch" and len(sent) == 2


@pytest.mark.parametrize("damage", ["missing_payload", "truncated_gzip", "duplicate_recording"])
def test_damaged_receipt_publishes_blocked_ledger_without_comparison(tmp_path, damage):
    import gzip
    from agent_eval_v192_recover import publish
    journal = RecoveryJournal.create(tmp_path / "broken", {}, source_kind="independent_mock")
    path = journal.directory(TASK) / "provider_tape.jsonl"
    guard = RecoveryGuard(journal, TASK, replace(CONFIG, api_key="fake"))
    asyncio.run(record_exchange(guard, path, lambda _: httpx.Response(200, json={"usage": USAGE}),
                                body=_request_body(), key="fake"))
    if damage == "missing_payload":
        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), response_raw=None)) + "\n")
    else:
        archive = path.with_suffix(".jsonl.gz")
        raw = gzip.compress(path.read_bytes())
        archive.write_bytes(raw[:-3] if damage == "truncated_gzip" else raw)
        if damage == "truncated_gzip":
            path.unlink()
    def recordings():
        return {p: p.read_bytes() for p in path.parent.glob("provider_tape*")}
    before = recordings()
    with journal.owner():
        assert not journal.reconcile()
        publish(journal, {"git_head": "HEAD"})
    result = json.loads((journal.root / "result.json").read_bytes())
    assert result["blocked"] == "receipt_mismatch" and result["sent_boundaries"] == 1
    assert result["metrics"] is None and result["comparison"] is None and before == recordings()


def test_lost_or_paused_live_owner_rejects_every_new_dispatch(tmp_path):
    journal = RecoveryJournal.create(tmp_path / "lost", {}, source_kind="nvidia_free")
    with journal._change() as state:
        state.update(owner_pid=os.getppid(), campaign_generation=3)
    key = journal.admit(TASK, BODY, 32)
    with journal._change() as state:
        state["paused_generation"] = 3
    with pytest.raises(BudgetStop):
        journal.send(TASK, key)
    with journal._change() as state:
        state.pop("paused_generation")
        state["owner_pid"] = os.getpid()
    with pytest.raises(BudgetStop):
        journal.send(TASK, key)
    assert journal.summary()["sent_boundaries"] == 0


def test_unknown_usage_never_turns_into_a_free_rate_limit_retry(tmp_path):
    j = RecoveryJournal.create(tmp_path / "limited", {}, source_kind="independent_mock")
    guard = RecoveryGuard(j, TASK, replace(CONFIG, api_key="fake"))
    body = _request_body()
    def limited(_):
        return httpx.Response(429, headers={"Retry-After": "2"}, json={"error": "limited"})
    with pytest.raises(BudgetStop):
        asyncio.run(record_exchange(guard, j.directory(TASK) / "provider_tape.jsonl", limited, body=body, key="fake"))
    assert j.summary()["unknown_requests"] == 1 and not j.reconcile()
    with pytest.raises(BudgetStop):
        j.admit(list(POSITIONS)[1], body, 32)


def test_failure_packet_source_identity_tool_names_and_first_seen_clock(tmp_path):
    from agent_eval.failure_cases import capture_tools
    j = RecoveryJournal.create(tmp_path / "case", {"permissions_sha256":"fixture"}, source_kind="independent_mock")
    args = {"private": "unshared value"}
    record = {"conversation":{"entries":[
        {"entry_type":"message","payload":{"role":"assistant","tool_calls":[{"tool_call_id":"c","tool_id":"run_operation","arguments":args}]}},
        {"entry_type":"message","created_at":"2026-11-20T12:00:00+00:00","payload":{"role":"tool","tool_call_id":"c","name":"run_operation",
          "content":json.dumps({"ok":False,"error":"bad_input","error_details":[{"message":"broken JSON private"}]})}}
    ]}}
    (j.directory(TASK) / "record.json").write_text(json.dumps(record))
    capture_tools(j,TASK,record)
    packet = j.failures()[0]
    assert packet["observed_at"] == 1795176000
    assert packet["state"]["expected"]["tool"] == "run_operation"
    assert "private" not in json.dumps(packet)


def test_live_cost_is_bound_to_the_specific_fix_and_unknown_is_not_zero(tmp_path):
    from agent_eval.failure_cases import fix_cost
    j = RecoveryJournal.create(tmp_path / "source", {}, source_kind="independent_mock")
    j.block("fixture_cut", TASK)
    fixture = j.failures()[0]
    unrelated = RecoveryJournal.create(tmp_path / "unrelated", {}, source_kind="nvidia_free")
    with pytest.raises(ValueError, match="binding"):
        fix_cost(fixture, unrelated)
    fix = RecoveryJournal.create(tmp_path / "tagged", {"repair_state_digest": fixture["state_digest"]}, source_kind="nvidia_free")
    with fix._change() as state:
        state.update(owner_pid=os.getppid(), campaign_generation=1)
    key = fix.admit(TASK,BODY,32)
    fix.send(TASK,key)
    with fix.owner():
        assert not fix.reconcile()
    assert fix_cost(fixture, fix) == {"real_calls_for_fix": None, "confirmed_calls_for_fix": 0,
                                     "possible_calls_for_fix": 1, "fix_scope_sha256": fix.state["scope_sha256"]}


def test_reconcile_rejects_changed_durable_scores(tmp_path):
    r = RecoveryJournal.create(tmp_path / "scored", {}, source_kind="independent_mock")
    d = r.directory(TASK)
    (d / "record.json").write_text('{"status":"ran"}')
    (d / "score.json").write_text('{"grader":"fixture"}')
    r.terminal(TASK,"ran",scored=True)
    (d / "score.json").write_text('{"grader":"different"}')
    assert not r.reconcile()
    with pytest.raises(BudgetStop):
        r.admit(list(POSITIONS)[1], BODY, 40)
    assert r.summary()["sent_boundaries"] == 0


def test_tool_refusal_gets_a_replayable_prefix_before_the_position_has_a_final_record(tmp_path):
    from agent_eval.failure_cases import ToolMonitor, load_source
    j = RecoveryJournal.create(tmp_path / "stream", {}, source_kind="independent_mock")
    gen = j.directory(TASK) / "generation-7"
    sessions = gen / "project/workbench/agent-sessions"
    sessions.mkdir(parents=True)
    entries = [
        {"entry_type":"message","payload":{"role":"assistant","tool_calls":[{"tool_call_id":"a","arguments":{"secret":"fixture"}}]}},
        {"entry_type":"message","created_at":"2026-11-20T12:00:00Z","payload":{"role":"tool","name":"run_operation",
            "tool_call_id":"a","content":json.dumps({"ok":False,"error_details":[{"message":"broken JSON"}]})}}]
    source = sessions / "agent_chain_confidential.jsonl"
    source.write_text("".join(json.dumps(e)+"\n" for e in entries))
    monitor = ToolMonitor(j,TASK,gen)
    monitor.poll()
    packet = j.failures()[0]
    assert packet["state"]["source"]["kind"] == "session_prefix"
    assert "confidential" not in json.dumps(packet) and "secret" not in json.dumps(packet)
    with source.open("a") as f:
        f.write(json.dumps({"entry_type":"message","payload":{"role":"user","content":"adjacent"}})+"\n")
    monitor.poll()
    original, project = load_source(j,packet)
    assert original["conversation"]["entries"] == entries and project == gen / "project"
    assert not (j.directory(TASK) / "record.json").exists() and len(j.failures()) == 1


def test_final_report_uses_frozen_metrics_for_every_position_even_with_no_receipts(tmp_path):
    from agent_eval_v192_recover import publish
    from agent_eval_v192_pilot import baseline
    from agent_eval_v192_sentinel import DEFAULT_SOURCE
    j = RecoveryJournal.create(tmp_path / "report", {}, source_kind="independent_mock")
    publish(j, {"baseline": baseline(DEFAULT_SOURCE), "git_head":"HEAD"})
    result = json.loads((j.root / "result.json").read_bytes())
    assert result["comparison"]["assessment"] == "offline_fixture"
    assert result["real_requests_per_scorable_position"] == {"numerator":0,"denominator":0,"ratio":None}
    assert set(result["metrics"]) == set(POSITIONS)


@pytest.mark.parametrize("cut,phase,unknown", [
    ("before_send", "admitted", False),
    ("after_send", "sent", True),
    ("after_receipt", "receipt", False),
])
def test_five_ask_process_recovery(tmp_path, cut, phase, unknown):
    from collections import Counter
    import signal
    from agent_eval.five_ask_recovery import FiveAskMockJournal
    from agent_eval_v192_ask_pair_plan import CAP

    worker_code = "from agent_eval.five_ask_recovery import drill_worker; import sys; sys.exit(drill_worker(*sys.argv[1:]))"
    names = list(FiveAskMockJournal.position_limits)
    done, interrupted = names[2:4]
    plan = {"schema": "five-ask-offline-pair-plan/v1", "status": "proposed_only",
            "authorized_new_requests": 0, "proposed_total_request_cap": len(names) * CAP,
            "positions": [{"name": n, "proposed_request_cap": CAP} for n in names]}
    evidence = os.environ.get("WORKBENCH_A02_FIVE_CUT_ROOT")
    root = Path(evidence) / cut if evidence else tmp_path / cut
    journal = FiveAskMockJournal.create(root, plan, source_kind="independent_mock")

    def run_worker(name):
        worker = child(worker_code, root, "none", name)
        try:
            return worker.wait(timeout=20)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait()

    server = child(SERVICE, root)
    proc = None
    try:
        assert run_worker(done) == 0
        previous = journal.state["positions"][done]
        proc = child(worker_code, root, cut, interrupted)
        wait_for(root / ("cut-" + cut))
        assert journal.state["positions"][interrupted]["attempts"][-1]["phase"] == phase
        proc.kill()
        assert proc.wait(timeout=5) == -signal.SIGKILL
        ledger = root / "mock-count.jsonl"
        before = ledger.read_bytes()
        assert len(before.splitlines()) == (1 if cut == "before_send" else 2)
        for name in [interrupted, *names]:
            assert run_worker(name) == (86 if unknown else 0)
        after = ledger.read_bytes()
        rows = [json.loads(line) for line in after.splitlines()]
        assert after.startswith(before)
        positions = journal.state["positions"]
        dispatched = [attempt["body_sha256"] for pos in positions.values()
                      for attempt in pos["attempts"] if "sent_at" in attempt]
        counts = Counter(row["body_sha256"] for row in rows)
        assert counts == Counter(dispatched)
        assert len(counts) == len(rows) == (2 if unknown else len(names))
        assert positions[done] == previous
        for filename in ("score", "record"):
            digest = hashlib.sha256((journal.directory(done) / (filename + ".json")).read_bytes())
            assert digest.hexdigest() == previous["terminal"][filename + "_sha256"]
        state = journal.summary()
        assert state["scored_positions"] == state["known_usage_requests"] == (1 if unknown else 5)
        assert state["unknown_requests"] == int(unknown)
        assert state["real_requests"] == state["duplicate_postscore_dispatches_in_journal"] == 0
        if unknown:
            assert state["blocked"] == "sent_without_receipt"
        if evidence:
            proof = {"cut": cut, "phase_before_kill": phase, "worker_exit": proc.returncode,
                     "summary": state, "receiver_sha256": hashlib.sha256(after).hexdigest(),
                     "deliveries_by_digest": counts, "preserved_terminal": previous["terminal"]}
            (root / "cut-proof.json").write_text(json.dumps(proof, sort_keys=True) + "\n")
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()
        (root / "shutdown").touch()
        server.wait(timeout=5)
