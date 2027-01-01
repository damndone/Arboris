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
    replay_round._replay_one("qrdata.006", tmp_path / "round", tmp_path / "out", registration)
    assert seen[0][-4:] == ["--reason", "checks added", "--compare-round", "r1"]
    task = tmp_path / "out" / "qrdata40" / "ask" / "qrdata.006"
    for key in ("WORKBENCH_AGENT_RECOVERY_DIR", "WORKBENCH_EGRESS_AUDIT_DIR", "WORKBENCH_DOMAIN_MEMORY_ROOT"):
        assert Path(environments[0][key]).parent == task, "Keep replay state under the isolated task directory"


def test_a_recorded_development_round_replays_on_its_own_suite(monkeypatch, tmp_path):
    """W0 dev18-ask (2026-12-13): every task failed as an unknown external task id."""
    seen = []
    monkeypatch.setattr(replay_round.subprocess, "run",
                        lambda command, **kwargs: seen.append(command) or subprocess.CompletedProcess(command, 0))
    monkeypatch.setattr(replay_round.compact_rounds, "compact", lambda root, skip: {})
    replay_round._replay_one("leverage.open", tmp_path / "round", tmp_path / "out", ["--reason", "r"], suite="dev")
    replay_round._replay_one("qrdata.006", tmp_path / "round", tmp_path / "out", ["--reason", "r"])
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
    replay_round._replay_one("qrdata.006", tmp_path / "round", tmp_path / "out", ["--reason", "r"])
    assert compacted == [(tmp_path / "out" / "qrdata40" / "ask" / "qrdata.006", set())]


def test_a_replay_with_tasks_that_did_not_run_says_so_and_fails(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(replay_round, "_replay_one",
                        lambda task, *args: (task, 1 if task == "qrdata.007" else 0))
    monkeypatch.setattr(replay_round, "compare",
                        lambda round_folder, out, tasks: {"recorded_refusals": 0, "replayed_refusals": 0,
                                                   "tasks_diverged": 0, "tasks": [{"task": "qrdata.006", "status": "ran"}]})
    monkeypatch.setattr(sys, "argv", ["replay_round.py", str(tmp_path / "round"), str(tmp_path / "out"),
                                      "--tasks", "qrdata.006,qrdata.007", "--reason", "r", "--workers", "1"])
    assert replay_round.main() == 1
    assert "REPLAY INCOMPLETE: 1 of 2 tasks did not run (qrdata.007)" in capsys.readouterr().out
    report = json.loads((tmp_path / "out" / "replay_report.json").read_text())
    assert report["tasks_failed"] == ["qrdata.007"]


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


def test_only_certified_qr_recordings_enter_replay_and_comparison(tmp_path, monkeypatch):
    from agent_eval.retest_panels import QR_CERTIFIED, QR55
    from agent_eval import replay_check
    import pytest

    source, out = tmp_path / "source", tmp_path / "out"
    for root in (source, out):
        for name in QR55:
            task = root / "qrdata40" / "ask" / name / "tasks" / (name + ".r1")
            task.mkdir(parents=True)
            (task / "record.json").write_text('{"status":"ran"}')
    assert set(replay_round._recorded_tasks(source)) == set(QR_CERTIFIED)
    assert len(replay_round.compare(source, out)["tasks"]) == 29
    assert len(replay_round.compare(source, out, QR_CERTIFIED[:1])["tasks"]) == 1
    invalid = next(iter(set(QR55) - set(QR_CERTIFIED)))
    monkeypatch.setattr(sys, "argv", ["replay_round.py", str(source), str(out), "--reason", "test", "--tasks", invalid])
    with pytest.raises(SystemExit, match="2"):
        replay_round.main()
    (source / "qrdata40" / "ask" / QR_CERTIFIED[0] / "tasks" / (QR_CERTIFIED[0] + ".r1") / "record.json").unlink()
    with pytest.raises(ValueError, match="exactly"):
        replay_check.prepare([dict(name="qr55", round=str(source))])


def test_cache_needs_complete_evidence_and_matching_tape(tmp_path):
    from agent_eval import replay_check
    panel = dict(name="dev", round=str(tmp_path), suite="dev")
    case = tmp_path / "tasks" / "dev.r1"
    case.mkdir(parents=True)
    (case / "record.json").write_bytes(b"{}")
    tape = case / "provider_tape.jsonl"
    tape.write_bytes(b"old")
    key = replay_check.prepare([panel])
    row = dict(**panel, first_changes={"dev": None}, not_run=[])
    saved = dict(state=key, storage_after=0, panels={"dev": row})
    assert replay_check.reusable(saved, key, [panel])
    row["not_run"] = ["dev"]
    assert not replay_check.reusable(saved, key, [panel])
    row["not_run"] = []
    tape.write_bytes(b"new")
    assert replay_check.prepare([panel]) != key
    assert not replay_check.reusable(saved, key, [panel])


def test_retry_counts_each_task_once_and_omits_no_refusals(tmp_path, monkeypatch):
    from agent_eval import replay_check
    def run(panel, folder, tasks, *args):
        assert tasks == (["b"] if folder.name == "retry" else ["a", "b"])
        return {tasks[0]: dict(first_change=None, replayed_refusal_actions={"decide": 1})}
    monkeypatch.setattr(replay_check, "replay_tasks", run)
    result = replay_check.replay_panel(dict(tasks=["a", "b"]), tmp_path, 1, "test")
    assert result["refusal_actions"] == {"decide": 2}
    assert result["not_run"] == [] and result["first_changes"] == {"a": None, "b": None}


def test_comparison_requires_same_inputs_or_matching_legacy_recording():
    from agent_eval.replay_check import baseline_changes
    panel = dict(inputs="new", tasks=["a"], round="/new/round/qr55")
    previous = dict(round="/old/round/qr55", first_changes={"a": None, "b": None})
    history = {"panels": {"qr55": previous}}
    assert baseline_changes(history, "qr-certified-ask", panel) == previous["first_changes"]
    previous["inputs"] = "different"
    assert baseline_changes(history, "qr-certified-ask", panel) is None
    previous["inputs"] = "new"
    previous["not_run"] = ["a"]
    assert baseline_changes(history, "qr-certified-ask", panel) is None
