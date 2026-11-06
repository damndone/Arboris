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


def _group(tmp_path, tasks, grades, *, suite="external", mode="ask", repeat=1):
    tmp_path.mkdir()
    (tmp_path / "run_meta.json").write_text(json.dumps(
        {"suite": suite, "policy": {"mode": mode}, "tasks": tasks, "repeat": repeat}
    ))
    path = tmp_path / "grades-v2.json"
    path.write_text(json.dumps({"summary": {"grader": "v2"}, "tasks": grades}))
    return path


def _audit(tmp_path, slots, *groups):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(slots))
    return subprocess.run([sys.executable, str(SCRIPT), str(plan), *map(str, groups)],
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
