"""Audit existing grades against a frozen list of suite/task_id/mode/repeat slots.

Pass the JSON plan followed by grade JSON files, each beside its run_meta.json.
The report goes to stdout. The audit reads scores without rerunning the grader.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re


_FIELDS = ("suite", "task_id", "mode", "repeat")
_TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_TASK_RUN = re.compile(r"(.+)\.r([1-9][0-9]*)")
_OUTCOMES = ("correct", "incorrect", "interrupted", "missing", "ran_unscored")


def _slot(suite, task_id, mode, repeat):
    if suite not in ("dev", "heldout", "external") or mode not in ("legacy", "ask", "auto"):
        raise ValueError("a slot needs a valid suite and mode")
    if not isinstance(task_id, str) or not _TASK.fullmatch(task_id):
        raise ValueError("a slot needs a canonical task_id")
    if type(repeat) is not int or repeat < 1:
        raise ValueError("a slot repeat must be a positive integer")
    return suite, task_id, mode, repeat


def _source(suite, task_id):
    return task_id.partition(".")[0] if suite == "external" else None


def _read_grades(plan, groups):
    declared = set()
    seen = {}
    for meta, grades in groups:
        suite, mode, repeat = meta["suite"], meta["policy"]["mode"], meta["repeat"]
        tasks = meta["tasks"]
        if not isinstance(tasks, list) or not tasks:
            raise ValueError("run_meta must declare a nonempty task list")
        task_ids = {_slot(suite, task, mode, repeat)[1] for task in tasks}
        if len(task_ids) != len(tasks):
            raise ValueError("duplicate tasks in run_meta")
        expected = {key for key in plan if key[0] == suite and key[1] in task_ids
                    and key[2] == mode and key[3] <= repeat}
        if len(expected) != len(tasks) * repeat:
            raise ValueError("unexpected run_meta slots outside the frozen plan")
        if declared & expected:
            raise ValueError("duplicate run_meta slots across grade files")
        declared.update(expected)
        if not isinstance(grades["tasks"], list):
            raise ValueError("grades must contain a task list")
        for row in grades["tasks"]:
            match = _TASK_RUN.fullmatch(row["task"])
            if not match:
                raise ValueError("a grade task must have a .r<repeat> suffix")
            task_id, rep = match.groups()
            key = _slot(suite, task_id, mode, int(rep))
            if key not in expected or row.get("suite", suite) != suite or row.get("mode", mode) != mode:
                raise ValueError(f"unexpected grade for {key}")
            if key in seen:
                raise ValueError(f"duplicate grade for {key}")
            source = _source(suite, task_id)
            if row.get("source", source) != source:
                raise ValueError(f"unexpected grade source for {key}")
            status, correct = row["status"], row.get("correct")
            if not isinstance(status, str) or not status or (correct is not None and type(correct) is not bool):
                raise ValueError(f"invalid grade status or correctness for {key}")
            if status != "ran":
                outcome = "interrupted"
            elif correct is None:
                outcome = "ran_unscored"
            else:
                outcome = "correct" if correct else "incorrect"
            seen[key] = status, outcome
    return seen


def audit_coverage(plan, groups):
    """Join the planned slots to (run_meta, grade document) pairs."""
    if not isinstance(plan, list) or not plan:
        raise ValueError("plan must be a nonempty list of explicit slots")
    slots = [_slot(**row) for row in plan]
    expected = set(slots)
    if len(expected) != len(slots):
        raise ValueError("duplicate planned slot")
    grades = _read_grades(expected, groups)
    rows = []
    counts = defaultdict(Counter)
    for key in slots:
        suite, task_id, mode, repeat = key
        status, outcome = grades.get(key, (None, "missing"))
        rows.append({**dict(zip(_FIELDS, key)), "grade_status": status, "outcome": outcome})
        counts[(suite, mode, repeat, _source(suite, task_id))][outcome] += 1
    summaries = []
    for (suite, mode, repeat, source), outcomes in sorted(counts.items()):
        total = sum(outcomes.values())
        correct = outcomes["correct"]
        scored = correct + outcomes["incorrect"]
        summaries.append({
            "suite": suite, "mode": mode, "repeat": repeat, "source": source,
            "planned": total, "scored": scored, **{name: outcomes[name] for name in _OUTCOMES},
            "conditional_accuracy": correct / scored if scored else None,
            "planned_accuracy": correct / total if scored or source in ("qrdata", "replication") else None,
        })
    return {"groups": summaries, "slots": rows}


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("plan", type=Path)
    parser.add_argument("grades", type=Path, nargs="*")
    args = parser.parse_args()
    try:
        result = audit_coverage(_read(args.plan), [
            (_read(path.with_name("run_meta.json")), _read(path)) for path in args.grades
        ])
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
