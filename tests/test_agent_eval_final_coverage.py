"""Final coverage accounts for every frozen task without rerunning its grader."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/agent_eval/final_coverage.py"


def _slot(task_id, *, suite="external", mode="ask", repeat=1):
    return {"suite": suite, "task_id": task_id, "mode": mode, "repeat": repeat}


def _group(tmp_path, tasks, grades, *, suite="external", mode="ask", repeat=1, candidate=None):
    tmp_path.mkdir()
    (tmp_path / "run_meta.json").write_text(json.dumps(
        {"suite": suite, "policy": {"mode": mode}, "tasks": tasks, "repeat": repeat,
         "git_head": candidate, "product_dirty": False}
    ))
    path = tmp_path / "grades-v2.json"
    path.write_text(json.dumps({"summary": {"grader": "v2"}, "tasks": grades}))
    return path


def _audit(tmp_path, slots, *groups, pass3_candidate=None):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(slots))
    options = ["--pass3-candidate", pass3_candidate] if pass3_candidate else []
    return subprocess.run([sys.executable, str(SCRIPT), str(plan), *map(str, groups), *options],
                          capture_output=True, text=True, check=False)


def test_qr_coverage_uses_all_40_frozen_slots_and_preserves_the_grades(tmp_path):
    ids = [f"qrdata.{i:03d}" for i in range(40)]
    grades = [{"task": f"{task}.r1", "suite": "external", "source": "qrdata",
               "status": "ran", "correct": i < 30} for i, task in enumerate(ids[:37])]
    grades.append({"task": f"{ids[37]}.r1", "status": "task_stopped", "source": "qrdata"})
    group = _group(tmp_path / "qr", ids, grades)
    original = group.read_bytes()

    result = _audit(tmp_path, [_slot(task) for task in ids], group)

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    totals = report["groups"][0]
    assert totals["planned"] == 40 and totals["scored"] == 37
    assert {name: totals[name] for name in ("correct", "incorrect", "interrupted", "missing")} == {
        "correct": 30, "incorrect": 7, "interrupted": 1, "missing": 2,
    }
    assert totals["conditional_accuracy"] == 30 / 37 and totals["planned_accuracy"] == 30 / 40
    assert report["slots"][37]["grade_status"] == "task_stopped"
    assert group.read_bytes() == original


def test_modes_and_repeats_are_distinct_and_unscored_grades_stay_unscored(tmp_path):
    task = "dev.open"
    planned = [_slot(task, suite="dev", mode=mode, repeat=repeat)
               for mode in ("ask", "auto") for repeat in (1, 2)]
    ask = _group(tmp_path / "ask", [task], [{"task": f"{task}.r1", "status": "ran", "completed_marker": True}],
                 suite="dev", repeat=2)
    auto = _group(tmp_path / "auto", [task], [{"task": f"{task}.r2", "status": "harness_error"}],
                  suite="dev", mode="auto", repeat=2)

    result = _audit(tmp_path, planned, ask, auto)

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert [row["outcome"] for row in report["slots"]] == ["ran_unscored", "missing", "missing", "interrupted"]
    assert all(group["planned_accuracy"] is None for group in report["groups"])


def test_unstarted_qr_group_keeps_its_planned_denominator(tmp_path):
    result = _audit(tmp_path, [_slot("qrdata.001")])
    assert result.returncode == 0, result.stderr
    totals = json.loads(result.stdout)["groups"][0]
    assert totals["planned"] == totals["missing"] == 1
    assert totals["conditional_accuracy"] is None and totals["planned_accuracy"] == 0


@pytest.mark.parametrize(("defect", "message"), [
    ("duplicate plan", "duplicate planned slot"),
    ("duplicate grade", "duplicate grade"),
    ("unexpected grade", "unexpected grade"),
    ("wrong mode", "unexpected run_meta slots"),
    ("unplanned declaration", "unexpected run_meta slots"),
    ("overlapping groups", "duplicate run_meta slots"),
])
def test_ambiguous_or_out_of_scope_records_are_rejected(tmp_path, defect, message):
    task = "qrdata.001"
    plan = [_slot(task)]
    rows = [{"task": f"{task}.r1", "status": "ran", "correct": True}]
    tasks = [task]
    mode = "ask"
    if defect == "duplicate plan":
        plan += plan
    elif defect == "duplicate grade":
        rows += rows
    elif defect == "unexpected grade":
        rows[0]["task"] = f"{task}.r2"
    elif defect == "wrong mode":
        mode = "auto"
    elif defect == "unplanned declaration":
        tasks.append("qrdata.002")
    groups = [_group(tmp_path / "qr", tasks, rows, mode=mode)]
    if defect == "overlapping groups":
        groups.append(_group(tmp_path / "rerun", tasks, [], mode=mode))

    result = _audit(tmp_path, plan, *groups)

    assert result.returncode != 0 and message in result.stderr


PASS3_CASES = SCRIPT.with_name("pass3-cases.txt").read_text(encoding="utf-8").splitlines()
CANDIDATE = "1" * 40


def _pass3_plan():
    return [_slot(case, suite="dev", mode=mode, repeat=rep)
            for mode in ("ask", "auto") for case in PASS3_CASES for rep in (1, 2, 3)]


def test_pass3_has_two_fixed_denominators_and_no_credit_for_missing_or_wrong_trials(tmp_path):
    ask_rows, auto_rows = [], []
    for i, case in enumerate(PASS3_CASES):
        for rep in (1, 2, 3):
            row = {"task": f"{case}.r{rep}", "status": "ran", "grader": "v2", "completed_marker": True,
                   "appropriate_family_used": True, "estimate": {"applicable": True, "recovered": True}}
            if i != 14 or rep != 2:
                ask_rows.append(row if i != 15 or rep != 3 else {**row, "appropriate_family_used": False})
            if i == 16 and rep == 2:
                ask_rows[-1] = {**row, "estimate": {"applicable": True, "recovered": False}}
            if i == 17 and rep == 1:
                ask_rows[-1] = {**row, "completed_marker": False}
            auto_rows.append(row if i < 13 or rep != 3 else {"task": row["task"], "status": "task_stopped"})
    ask = _group(tmp_path / "ask", PASS3_CASES, ask_rows, suite="dev", repeat=3, candidate=CANDIDATE)
    auto = _group(tmp_path / "auto", PASS3_CASES, auto_rows, suite="dev", mode="auto", repeat=3, candidate=CANDIDATE)

    result = _audit(tmp_path, _pass3_plan(), ask, auto, pass3_candidate=CANDIDATE)

    assert result.returncode == 1, result.stderr
    gate = json.loads(result.stdout)["pass3"]
    assert gate["passed"] is False
    assert [(gate["modes"][mode]["passed_cases"], gate["modes"][mode]["planned_cases"],
             gate["modes"][mode]["passed"]) for mode in ("ask", "auto")] == [(14, 18, True), (13, 18, False)]
    ask_trials = gate["modes"]["ask"]["cases"]
    assert ask_trials[PASS3_CASES[14]][1] == "missing"
    assert ask_trials[PASS3_CASES[15]][2] == "method_mismatch"
    assert ask_trials[PASS3_CASES[16]][1] == "estimate_not_recovered"
    assert ask_trials[PASS3_CASES[17]][0] == "not_completed"


def test_pass3_will_not_pool_other_candidates_or_shrink_the_frozen_plan(tmp_path):
    group = _group(tmp_path / "ask", PASS3_CASES, [], suite="dev", repeat=3, candidate="2" * 40)
    rejected = _audit(tmp_path, _pass3_plan(), group, pass3_candidate=CANDIDATE)
    assert rejected.returncode != 0 and "frozen candidate" in rejected.stderr

    missing = _audit(tmp_path, _pass3_plan()[:-1], pass3_candidate=CANDIDATE)
    assert missing.returncode != 0 and "108 approved" in missing.stderr


@pytest.mark.parametrize(("completed", "expected_exit"), [(16, 1), (17, 0)])
def test_sealed_heldout_completion_uses_all_planned_slots(tmp_path, completed, expected_exit):
    from hashlib import sha256

    slots = [_slot(f"synthetic-{i}", suite="heldout", mode="auto" if i % 2 else "ask") for i in range(1, 22)]
    allocation = [{"ordinal": i, "mode": slot["mode"]} for i, slot in enumerate(slots, 1)]
    schedule = {"schema": "agent-heldout-schedule/v1", "slots": slots, "candidate_sha": CANDIDATE,
                "approval_receipt_sha256": "a" * 64, "allocation_sha256": sha256(
                    json.dumps(allocation, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}
    groups = []
    for mode in ("ask", "auto"):
        assigned = [slot["task_id"] for slot in slots if slot["mode"] == mode]
        rows = [{"task": f"{slot['task_id']}.r1", "status": "ran", "grader": "v2", "completed_marker": True}
                for slot in slots[:completed] if slot["mode"] == mode]
        group = _group(tmp_path / mode, assigned, rows, suite="heldout", mode=mode, candidate=CANDIDATE)
        meta_path = group.with_name("run_meta.json")
        meta_path.write_text(json.dumps({**json.loads(meta_path.read_text()), "approval_receipt_sha256": "a" * 64}))
        groups.append(group)
    result = _audit(tmp_path, schedule, *groups)
    assert result.returncode == expected_exit, result.stderr
    score = json.loads(result.stdout)["heldout"]
    assert score["completed"] == completed and score["planned"] == 21
    assert score["modes"]["ask"]["planned"] == 10 and score["modes"]["auto"]["planned"] == 11

    meta_path = groups[0].with_name("run_meta.json")
    meta_path.write_text(json.dumps({**json.loads(meta_path.read_text()), "git_head": "2" * 40}))
    rejected = _audit(tmp_path, schedule, *groups)
    assert rejected.returncode == 2 and "frozen candidate" in rejected.stderr


def test_dev_grading_and_calibration_do_not_load_heldout_material():
    check = """
from importlib.abc import MetaPathFinder
import sys

class DenyHeldout(MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname == "agent_eval.heldout":
            raise AssertionError("dev grader loaded heldout material")

sys.meta_path.insert(0, DenyHeldout())
sys.path.insert(0, sys.argv[1])
import agent_eval_grade
import agent_eval_judge
assert agent_eval_grade.scenario_for_record({"scenario": "iv_valid"}).id == "iv_valid"
"""
    result = subprocess.run([sys.executable, "-c", check, str(SCRIPT.parents[1])],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
