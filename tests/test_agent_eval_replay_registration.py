"""A replay registers each task with the round registry, as every round must.

A replay of panel qr55-ask-2e16e741 left a 6 MB evidence.json uncompressed after each task; the storage guard then
refused the next 11 tasks as unshared duplicates, and the report still said "diverged 0 of 44" with exit 0.
"""
import json
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/agent_eval"))

import replay_round  # noqa: E402


def test_each_replayed_task_carries_the_reason_and_compared_round(monkeypatch, tmp_path):
    seen = []
    environments = []

    def worker(command, **kwargs):
        seen.append(command)
        environments.append(kwargs["env"])
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setenv("WORKBENCH_AGENT_RECOVERY_DIR", str(tmp_path / "personal"))
    monkeypatch.setattr(replay_round.subprocess, "run", worker)
    monkeypatch.setattr(replay_round.compact_rounds, "compact", lambda root, skip: {})
    registration = replay_round.registration_arguments(Namespace(reason="checks added", compare_round="r1", repeat_reason=""))
    replay_round._replay_one("qrdata.1", tmp_path / "round", tmp_path / "out", registration)
    assert seen[0][-4:] == ["--reason", "checks added", "--compare-round", "r1"]
    task = tmp_path / "out" / "qrdata40" / "ask" / "qrdata.1"
    for key in ("WORKBENCH_AGENT_RECOVERY_DIR", "WORKBENCH_EGRESS_AUDIT_DIR", "WORKBENCH_DOMAIN_MEMORY_ROOT"):
        assert Path(environments[0][key]).parent == task, "Keep replay state under the isolated task directory"


def test_a_recorded_development_round_replays_on_its_own_suite(monkeypatch, tmp_path):
    """W0 dev18-ask (2026-12-13): every task failed as an unknown external task id."""
    seen = []
    monkeypatch.setattr(replay_round.subprocess, "run",
                        lambda command, **kwargs: seen.append(command) or subprocess.CompletedProcess(command, 0))
    monkeypatch.setattr(replay_round.compact_rounds, "compact", lambda root, skip: {})
    replay_round._replay_one("leverage.open", tmp_path / "round", tmp_path / "out", ["--reason", "r"], suite="dev")
    replay_round._replay_one("qrdata.1", tmp_path / "round", tmp_path / "out", ["--reason", "r"])
    assert [command[command.index("--suite") + 1] for command in seen] == ["dev", "external"]


def test_a_replay_without_a_reason_is_refused_before_any_task():
    result = subprocess.run([sys.executable, str(ROOT / "scripts/agent_eval/replay_round.py"), "round", "out"],
                            capture_output=True, text=True)
    assert result.returncode == 2 and "--reason" in result.stderr


def test_a_repeat_reason_travels_with_the_replay():
    registration = replay_round.registration_arguments(Namespace(reason="r", compare_round="", repeat_reason="lost"))
    assert registration == ["--reason", "r", "--repeat-reason", "lost"]


def test_each_finished_task_is_compacted_before_the_next_starts(monkeypatch, tmp_path):
    compacted = []
    monkeypatch.setattr(replay_round.subprocess, "run",
                        lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    monkeypatch.setattr(replay_round.compact_rounds, "compact", lambda root, skip: compacted.append((root, skip)))
    replay_round._replay_one("qrdata.1", tmp_path / "round", tmp_path / "out", ["--reason", "r"])
    assert compacted == [(tmp_path / "out" / "qrdata40" / "ask" / "qrdata.1", set())]


def test_a_replay_with_tasks_that_did_not_run_says_so_and_fails(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(replay_round, "_replay_one",
                        lambda task, *args: (task, 1 if task == "qrdata.2" else 0))
    monkeypatch.setattr(replay_round, "compare",
                        lambda round_folder, out: {"recorded_refusals": 0, "replayed_refusals": 0,
                                                   "tasks_diverged": 0, "tasks": [{"task": "qrdata.1"}]})
    monkeypatch.setattr(sys, "argv", ["replay_round.py", str(tmp_path / "round"), str(tmp_path / "out"),
                                      "--tasks", "qrdata.1,qrdata.2", "--reason", "r", "--workers", "1"])
    assert replay_round.main() == 1
    assert "REPLAY INCOMPLETE: 1 of 2 tasks did not run (qrdata.2)" in capsys.readouterr().out
    report = json.loads((tmp_path / "out" / "replay_report.json").read_text())
    assert report["tasks_failed"] == ["qrdata.2"]


def test_focused_flat_recordings_are_compared_and_missing_sources_never_pass(monkeypatch, tmp_path):
    source, out = tmp_path / "recorded", tmp_path / "replay"
    flat = source / "tasks" / "known.r1" / "record.json"
    replay = out / "qrdata40" / "ask" / "known" / "tasks" / "known.r1" / "record.json"
    for path in (flat, replay):
        path.parent.mkdir(parents=True)
        receipt = {"role": "tool", "name": "read", "content": json.dumps({"ok": False})}
        path.write_text(json.dumps({"status": "ran", "conversation": {
            "entries": [{"entry_type": "message", "payload": receipt}]}}))
    assert replay_round._recorded_tasks(source) == ["known"], "Discover the flat single-task recording"
    summary = replay_round.compare(source, out)
    assert summary["recorded_refusals"] == summary["replayed_refusals"] == 1
    assert summary["tasks"][0]["aligned_results"] == 1
    monkeypatch.setattr(replay_round, "_replay_one", lambda task, *args: (task, 0))
    monkeypatch.setattr(sys, "argv", ["replay_round.py", str(tmp_path / "absent"), str(out),
                                      "--tasks", "known", "--reason", "offline"])
    assert replay_round.main() == 1, "A zero exit cannot certify a replay with no source record"


def test_a_zero_exit_with_only_transport_errors_is_incomplete(monkeypatch, tmp_path):
    source, out = tmp_path / "source", tmp_path / "out"
    for task, last in (("failed", "transport_error"), ("recovered", "idle")):
        for root in (source, out):
            path = root / "qrdata40" / "ask" / task / "tasks" / "run" / "record.json"
            path.parent.mkdir(parents=True)
            turns = [{"status": "transport_error"}, {"status": last}] if root == out else [{"status": "idle"}]
            path.write_text(json.dumps({"status": "ran", "conversation": {"turns": turns}}))
    monkeypatch.setattr(replay_round, "_replay_one", lambda task, *args: (task, 0))
    monkeypatch.setattr(sys, "argv", ["replay_round.py", str(source), str(out), "--reason", "offline"])
    assert replay_round.main() == 1, "Fail a replay that never reached a working turn even if the worker exited zero"
    report = json.loads((out / "replay_report.json").read_text())
    assert report["tasks_failed"] == ["failed"] and report["tasks_diverged"] == 0
    assert {row["task"]: row["status"] for row in report["tasks"]} == {
        "failed": "transport_error", "recovered": "ran"}, "Keep even failed projects in the closed-input index"
