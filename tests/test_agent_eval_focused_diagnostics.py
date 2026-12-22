"""Small diagnostic selections must never be reported as complete panels."""

import json

import pytest

from agent_eval.focused_diagnostics import launch, live_receipts, previously_explored, select_tasks
from agent_eval.recorder import _Tape
from agent_eval.retest_panels import QR55


def test_diagnostics_keep_wrong_and_slow_once_and_separate_provider_waits():
    results = {"incorrect": dict(correct=False, wall_s=10, adjusted_s=10),
               "waiting": dict(correct=True, wall_s=90, adjusted_s=1),
               "slow": dict(correct=True, wall_s=9, adjusted_s=9)}
    selected = select_tasks(results, 2)
    assert selected["selected"] == ["incorrect", "slow"]
    assert selected["slow_wall"] == ["waiting", "incorrect"]
    assert selected["exploratory"]
    results["incorrect"]["correct"] = None
    with pytest.raises(ValueError, match="missing grades"):
        select_tasks(results, 2)


def test_only_registered_entrypoints_receive_the_limited_selection(tmp_path, monkeypatch):
    from agent_eval import budget
    parent_policy = budget.ACCEPT_UNKNOWN_USAGE
    selected = {"selected": list(QR55[:2]), "source": "recorded"}
    monkeypatch.setenv("WORKBENCH_EVAL_ACCEPT_UNKNOWN_USAGE", "1")
    monkeypatch.setenv("WORKBENCH_EVAL_MIN_START_INTERVAL_S", "18")
    for live in (False, True):
        command, env = launch(selected, tmp_path, live=live, reason="Check new scoped proposals.", estimate_gb=0.4)
        assert command[command.index("--tasks") + 1] == ",".join(QR55[:2])
        assert "--panel" not in command and "--paid-approval" not in command
        if live:
            assert "--exploratory-reason" in command and "--nvidia-free-ledger" in command
            assert "--nvidia-shared-serial-ledger" in command
            assert float(env["WORKBENCH_EVAL_MIN_START_INTERVAL_S"]) >= 18
            assert env["WORKBENCH_EVAL_ACCEPT_UNKNOWN_USAGE"] == "0"
            assert env["WORKBENCH_DOMAIN_MEMORY_ROOT"] == str(tmp_path / "domain-memory")
        else:
            assert command[1].endswith("replay_round.py") and command[command.index("--workers") + 1] == "1"
    assert budget.ACCEPT_UNKNOWN_USAGE is parent_policy
    with pytest.raises(ValueError, match="nonempty"):
        launch(dict(selected, selected=[]), tmp_path, live=True, reason="No dispatch.", estimate_gb=1)


def test_probe_can_only_tighten_the_default_dispatch_allowance(tmp_path, monkeypatch):
    selection = {"selected": list(QR55[:1]), "source": "recorded"}
    monkeypatch.setenv("WORKBENCH_EVAL_MIN_START_INTERVAL_S", "61")
    args = dict(live=True, reason="Verify remaining allowance.", estimate_gb=0.2)
    command, env = launch(selection, tmp_path, request_cap=7, **args)
    assert command[command.index("--nvidia-free-request-limit") + 1] == "7"
    assert float(env["WORKBENCH_EVAL_MIN_START_INTERVAL_S"]) >= 61
    assert env["WORKBENCH_EVAL_ACCEPT_UNKNOWN_USAGE"] == "0"
    for invalid in (0, -1, 21):
        with pytest.raises(ValueError, match="request cap"):
            launch(selection, tmp_path, request_cap=invalid, **args)


def test_small_probes_exclude_untouched_tasks_before_ranking():
    selection = {"selected": ["quick", "unseen", "slow"],
                 "timings": {name: {"adjusted_s": time} for name, time in (("unseen", 60), ("slow", 20), ("quick", 5))}}
    limited = previously_explored(selection, {"quick", "slow", "other"}, 1)
    assert limited["selected"] == ["slow"] and limited["candidates"] == selection["selected"]
    with pytest.raises(ValueError, match="No prior"):
        previously_explored(selection, set(), 1)
    eligible = {"quick", "slow", "other"}
    assert previously_explored(selection, eligible, None, ["quick"])["selected"] == ["quick"]
    for invalid in (["other"], ["unseen"], ["slow", "slow"]):
        with pytest.raises(ValueError, match="unique eligible"):
            previously_explored(selection, eligible, None, invalid)


def test_replay_profiles_count_utf8_bytes_without_storing_tool_or_message_text(tmp_path):
    log = tmp_path / "sizes.jsonl"
    tape = _Tape(tmp_path / "tape", "record", request_log=log)
    body = '{"tools":[{"name":"private"}],"messages":[{"role":"user","content":"数据"}]}'.encode()
    tape.log_request(body)
    raw = log.read_text()
    assert "private" not in raw and "数据" not in raw
    assert json.loads(raw)["request_bytes"] == len(body) and json.loads(raw)["tool_count"] == 1


def test_stability_keeps_key_order_and_unknown_legacy_profiles_separate(tmp_path):
    from agent_eval.prefix_stability import report

    directory = tmp_path / "qrdata40/ask/case/tasks/attempt"
    directory.mkdir(parents=True)
    log = directory / "replayed_requests.jsonl"
    tape = _Tape(tmp_path / "tape", "record", request_log=log)
    for tool in ({"a": 1, "b": 2}, {"b": 2, "a": 1}, {"b": 2, "a": 1}):
        tape.log_request(json.dumps({"tools": [tool], "messages": []}).encode())
    legacy = json.loads(log.read_text().splitlines()[-1])
    legacy.pop("tools_ordered_sha256")
    with log.open("a") as stream:
        stream.write(json.dumps(legacy) + "\n")
    results = report(tmp_path)
    assert results["transitions"] == results["same_tools"] == 3
    assert results["ordered_pairs"] == 2 and results["same_ordered_tools"] == 1
    assert results["distinct_tools"] == 1 and results["distinct_ordered_tools"] == 2


def test_stopped_probe_keeps_the_charge_and_distinguishes_a_plan_that_was_not_saved(tmp_path):
    task = tmp_path / "tasks" / "stopped"
    task.mkdir(parents=True)
    entries = [{"entry_type": "message", "payload": {"role": "tool", "name": "update_plan",
                "content": json.dumps({"ok": True, "output": {"saved": saved}})}} for saved in (False, True)]
    (task / "record.json").write_text(json.dumps({"conversation": {"entries": entries}}))
    (task / "provider_tape.jsonl").write_text('{"status":429}\n')
    (tmp_path / "guard.json").write_text(json.dumps({"requests": 3, "stopped": True,
        "prompt_tokens": 123, "reservations": {"pending": {}}}))
    report = live_receipts(tmp_path)
    assert report["stopped"] and report["registered_attempts"] == 3 and report["known_prompt_tokens"] == 123
    assert report["tape"]["throttled"] == report["unresolved_reservations"] == 1
    assert report["receipts"]["plans_not_saved"] == 1 and report["receipts"]["first_update_plan_ok"] == 0
