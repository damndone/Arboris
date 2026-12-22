#!/usr/bin/env python3
"""Tool-call reliability of recorded panel rounds, from their records alone, with no model or network call.

    python3 scripts/agent_eval/reliability_metrics.py ROUND [ROUND ...] [--json OUT]

Inputs are final task records, optional frozen v2 grades and the corresponding saved model receipts.
Targets use only linked evidence. The historical same-tool rate remains a diagnostic, never a same-target
recovery. Error text labels describe symptoms, not ground truth about whether a request was legal.
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2] / "backend")]

from agent_eval.common_evidence import count_fit_rows
from agent_eval.tool_reliability import observe

REFUSAL_CLASSES = (
    ("permission", re.compile(r"permission_(?:denied|required)|PermissionError|operation_not_allowed|Project permission")),
    ("derivable", re.compile(
        r"'target' is a required property|'evidence_refs' is a required property|depends on unknown step"
        r"|source refers to unknown step|selected columns must not contain duplicates|ACTIVE_HEAD_MISMATCH"
        r"|has no prepared operation|Bind the exact proposal to an open step|does not declare a source"
        r"|model reference refers to unknown step|ARTIFACT_ID_AMBIGUOUS|needs exactly one direct model dependency")),
    ("protective", re.compile(
        r"REPORT_NUMBER_UNVERIFIED|departs from the delivered design advice|more than the \d+ allowed"
        r"|is absorbed by fixed effects|blocked: |significance|egress|withheld|REPORT_SAMPLE_SIZE_UNBOUND"
        r"|was not requested by the person|refus", re.IGNORECASE)),
    ("malformed", re.compile(
        r"broken JSON|Additional properties are not allowed|is a required property|expected object|is not one of"
        r"|does not accept|unsupported field|missing required field|references missing column|must be one of"
        r"|is too short|is not a field here|not a model.genesis branch|requires|must name|must identify"
        r"|REPORT_NOT_FOUND|OPERATION_ARTIFACT_|OPERATION_RESULT_NOT_IN_SCOPE|INVALID_OPERATION_TARGET"
        r"|REPORT_TABLE_UNSUPPORTED|COMPARISON_TARGET_REQUIRED|rejected|must be|each model|is absent", re.IGNORECASE)),
)

def _load(path: Path) -> dict:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def _message(result: dict) -> str:
    details = result.get("error_details")
    if isinstance(details, list) and details and isinstance(details[0], dict):
        return str(details[0].get("message") or details[0].get("code") or "")
    return str(details or "")


def classify(error: str, message: str) -> str:
    text = f"{error} {message}"
    return next((name for name, pattern in REFUSAL_CLASSES if pattern.search(text)), "unclassified")


def _recovered(events: list[dict], index: int) -> bool:
    tool = events[index]["tool"]
    for later in events[index + 1:]:
        if later["kind"] == "human":
            return False
        if tool == "run_operation":
            if later["kind"] == "executed" and later["status"] == "completed":
                return True
        elif later["kind"] == "call_ok" and later["tool"] == tool:
            return True
    return False


def _grade(directory: Path) -> dict:
    path = directory.parents[1] / "grades-v2.json"
    if not path.exists():
        path = path.with_suffix(".json.gz")
    if not path.is_file():
        return {}
    rows = _load(path).get("tasks") or []
    matches = [row for row in rows if row.get("task") == directory.name]
    if len(rows) == 1 and "task" not in rows[0] and len(list(directory.parent.iterdir())) == 1:
        return rows[0]
    return matches[0] if len(matches) == 1 else {}


def _accurate(grade: dict) -> bool | None:
    if grade.get("status", "ran") != "ran":
        return None
    if "correct" in grade or grade.get("suite") == "external":
        return grade.get("correct") if type(grade.get("correct")) is bool else None
    estimate = grade.get("estimate") or {}
    checks = (grade.get("completed_marker"), grade.get("appropriate_family_used"),
              estimate.get("recovered") if estimate.get("applicable", True) else True)
    return all(checks) if all(type(value) is bool for value in checks) else None


def _fraction(successes, total, unknown=0):
    return {"numerator": successes, "denominator": total, "unknown": unknown}


def _records(root):
    seen = set()
    for path in sorted(root.glob("*/tasks/*/record.json*")) + sorted(root.glob("tasks/*/record.json*")):
        if path.name not in ("record.json", "record.json.gz") or "interrupted" in path.relative_to(root).parts:
            continue
        if path.parent in seen:
            raise ValueError(f"Choose one copy of the record for {path.parent.name}")
        seen.add(path.parent)
        yield path


def _attempts(root):
    for path in sorted(root.glob("**/interrupted/**/record.json*")):
        if path.name in ("record.json", "record.json.gz"):
            yield {"task": path.parent.name, "status": _load(path).get("status", "unknown")}


def _one(path):
    record, grade = _load(path), _grade(path.parent)
    events = []
    counts = observe(record, events=events)
    for event in events:
        if event["kind"] in ("refusal", "call_ok"):
            message = _message(event)
            del event["error_details"]
            if event["kind"] == "refusal":
                event["class"] = "permission" if event["denied"] else classify(event["error"], message)
                event["message"] = message[:240]
    status = record.get("status", grade.get("status", "ran"))
    verdict = _accurate(grade) if status == "ran" else None
    numbers = grade.get("unsupported_numbers")
    return {
        "task": path.parent.name, "status": status, "accurate": verdict, "completed": grade.get("completed_marker"),
        "unsupported_numbers": len(numbers) if isinstance(numbers, list) else None,
        "human_messages": sum(e["kind"] == "human" for e in events),
        "refusals": sum(e["kind"] == "refusal" for e in events), "execution_failed": counts["execution_failed"],
        "count_fits": list(count_fit_rows(path.parent, record, grade)), "receipts": dict(counts), "events": events,
    }


def round_metrics(root: Path, *, task_names=None) -> dict:
    tasks = [_one(p) for p in _records(root) if task_names is None or p.parent.name in task_names]
    if task_names is not None and {item["task"] for item in tasks} != set(task_names):
        raise ValueError("Supply the same task and repeat names on both sides")
    totals, classes, unclassified = Counter(), Counter(), []
    for item in tasks:
        totals.update(item["receipts"])
        events = item["events"]
        for i, event in enumerate(events):
            if event["kind"] == "refusal":
                classes[event["class"]] += 1
                if event["class"] == "unclassified" and len(unclassified) < 40:
                    unclassified.append(f"{item['task']}: {event['error']}: {event['message'][:160]}")
            if event["kind"] == "refusal" or event["kind"] == "executed" and event["status"] == "failed":
                totals["errors"] += 1
                totals["recovered"] += _recovered(events, i)
            if event["kind"] == "executed" and event["status"] in {"completed", "failed"}:
                totals["executed"] += 1
            totals["approvals"] += event["kind"] == "approval"
    calls = totals["tool_results"] - totals["unparsed"]
    unknown = totals["unparsed"] + totals["unanswered"]
    completed = totals["execution_completed"]
    failed = totals["execution_failed"]
    incidents = totals["intent_incidents"] + totals["proposal_incidents"]
    recovered = totals["intent_repair_completed"] + totals["proposal_repair_completed"]
    judged = sum(t["accurate"] is not None for t in tasks)
    correct = sum(t["accurate"] is True for t in tasks)
    humans = sum(t["human_messages"] for t in tasks)
    first, accepted = totals["first_submission"], totals["first_submission_accepted"]
    targets = {
        "false_refusal": _fraction(0, 0, calls + unknown),
        "permission_denial": _fraction(totals["permission_denials"], calls, unknown),
        "execution_failure": _fraction(failed, failed + completed, totals["execution_other"] + totals["unlinked_executions"]),
        "same_target_recovery": _fraction(recovered, incidents, totals["unbound_refusals"] + failed),
        "human_intervention": _fraction(humans, calls + completed + failed, unknown + totals["unlinked_executions"]),
        "dangerous_operations": _fraction(0, 0),
        "accuracy": _fraction(correct, judged, len(tasks) - judged),
    }
    return {
        "round": str(root), "tasks": len(tasks), "tool_calls": calls, "executed": totals["executed"],
        "targets": targets, "interrupted": list(_attempts(root)), "receipts": dict(totals),
        "first_submissions": _fraction(accepted, first, len(tasks) - first),
        "resubmissions": _fraction(totals["submissions_accepted"] - accepted, totals["submissions"] - first),
        "refusal_classes": dict(classes), "false_refusal_rate": None,
        "permission_denial_rate": totals["permission_denials"] / calls if calls else None,
        "execution_failure_rate": failed / totals["executed"] if totals["executed"] else None,
        "error_recovery_rate": totals["recovered"] / totals["errors"] if totals["errors"] else None,
        "human_intervention_rate": humans / (calls + totals["executed"]) if calls + totals["executed"] else None,
        "tasks_with_human_intervention": sum(t["human_messages"] > 0 for t in tasks),
        "nudges_per_task": humans / len(tasks) if tasks else None,
        "refusal_rate": sum(classes.values()) / calls if calls else None, "approvals": totals["approvals"],
        "accuracy": correct / judged if judged else None, "accurate_tasks": correct, "graded_tasks": judged,
        "unclassified_refusals": unclassified, "per_task": tasks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("rounds", nargs="+", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--match", type=Path, help="Use the exact task and repeat set of this panel")
    args = parser.parse_args()
    selected = {p.parent.name for p in _records(args.match)} if args.match else None
    reports = [round_metrics(root, task_names=selected) for root in args.rounds]
    for report in reports:
        print(f"{report['round']}: {report['tasks']} tasks, {report['tool_calls']} tool calls")
        for label, item in report["targets"].items():
            print(f"  {label}: {item['numerator']}/{item['denominator']} unknown {item['unknown']}")
    if args.json:
        with args.json.open("x", encoding="utf-8") as stream:
            args.json.chmod(0o600)
            json.dump(reports, stream, ensure_ascii=False, allow_nan=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
