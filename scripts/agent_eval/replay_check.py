"""Replay the recorded panels on the working tree and list what a change made the Workbench refuse.

Every panel in the panels file is replayed with scripts/agent_eval/replay_round.py (zero provider
calls). Each task's first tool result that differs from its recording is kept in a result file
keyed by the product state (HEAD plus the uncommitted diff). The report compares that result with
a baseline result (by default the newest one of another product state) and lists:

* newly refused: a call the baseline accepted (or still matched) that this tree refuses;
* newly accepted: a call the baseline refused that this tree accepts;
* moved: any other change of a task's first divergent result.

Exit status 1 when a call is newly refused and its key is not listed in the explained file with a
reason, so a change that turns accepted calls into refusals cannot pass unnoticed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_eval import replay_round  # noqa: E402
import storage_guard  # noqa: E402

BATCH_ESTIMATE_GB = 0.3

CHECKS = ROOT / "local" / "replay-check"
PRODUCT_PATHS = ("backend", "scripts", "pyproject.toml", ":(exclude)scripts/agent_eval/replay_check.py")


def product_state() -> str:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    diff = subprocess.check_output(["git", "diff", "HEAD", "--binary", "--", *PRODUCT_PATHS], cwd=ROOT)
    untracked = subprocess.check_output(["git", "ls-files", "--others", "--exclude-standard", "--", *PRODUCT_PATHS],
                                        cwd=ROOT, text=True).split()
    digest = hashlib.sha256(diff)
    for name in sorted(name for name in untracked if not name.endswith("replay_check.py")):
        digest.update(name.encode() + b"\0" + (ROOT / name).read_bytes())
    return f"{head[:12]}-{digest.hexdigest()[:12]}" if diff or untracked else head[:12]


def recorded_tasks(round_folder: Path) -> dict[str, Path]:
    """Task name to the folder replay_round.compare reads its recording from."""
    flat = replay_round.recording_paths(round_folder)
    if flat:
        return {name: round_folder for name in flat}
    nested = {}
    for child in sorted(path for path in round_folder.iterdir() if path.is_dir()):
        for name in replay_round.recording_paths(child):
            nested[name] = child
    return nested


def fix_clones() -> None:
    """Byte-identical files left by tests or replays fail the storage guard; clone them before and after a batch."""
    subprocess.run([sys.executable, str(ROOT / "scripts/storage_guard.py"), "--fix-clones"], cwd=ROOT,
                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


def replay_tasks(panel: dict, out: Path, tasks: list[str], workers: int, reason: str, repeat: str) -> None:
    command = [sys.executable, "-B", str(ROOT / "scripts/agent_eval/replay_round.py"), panel["round"], str(out),
               "--suite", panel.get("suite", "external"), "--workers", str(workers), "--reason", reason,
               "--compare-round", panel.get("compare_round", Path(panel["round"]).name),
               "--repeat-reason", repeat, "--tasks", ",".join(tasks)]
    with open(out.parent / f"{panel['name']}.log", "a") as log:
        subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)


def missing(out: Path, tasks: list[str]) -> list[str]:
    return [task for task in tasks if not list(out.glob(f"qrdata40/ask/{task}/tasks/*/record.json"))]


def compared_rows(panel: dict, out: Path) -> dict[str, dict]:
    rows = {}
    for name, folder in recorded_tasks(Path(panel["round"])).items():
        for row in replay_round.compare(folder, out)["tasks"]:
            if row["task"] == name:
                rows[name] = row
    return rows


def first_changes(panel: dict, out: Path) -> dict[str, dict | None]:
    return {name: row.get("first_change") for name, row in compared_rows(panel, out).items()}


def refusal_actions(panel: dict, out: Path) -> dict[str, int]:
    """Replayed refusals by the next action they offer, over every replayed task of the panel."""
    totals: dict[str, int] = {}
    for row in compared_rows(panel, out).values():
        for action, count in (row.get("replayed_refusal_actions") or {}).items():
            totals[action] = totals.get(action, 0) + count
    return dict(sorted(totals.items()))


def run_check(panels: list[dict], state: str, workers: int) -> dict:
    folder = CHECKS / state
    folder.mkdir(parents=True, exist_ok=True)
    reason = (f"Per-change replay check of product state {state}: which recorded calls the working tree now "
              "refuses or accepts differently; offline, zero provider calls.")
    result = {"state": state, "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "panels": {}}
    fix_clones()
    receipt = storage_guard.write_batch_receipt(ROOT, folder, BATCH_ESTIMATE_GB)
    os.environ[storage_guard.BATCH_RECEIPT_ENV] = str(receipt)
    for panel in panels:
        out = folder / panel["name"]
        out.mkdir(parents=True, exist_ok=True)
        tasks = sorted(recorded_tasks(Path(panel["round"])))
        replay_tasks(panel, out, tasks, workers, reason,
                     "per-change replay check of the working tree against the recorded panels")
        left = missing(out, tasks)
        if left:
            retry = out / "retry"
            replay_tasks(panel, retry, left, workers, reason, "retry of tasks the first pass did not run")
        changes = first_changes(panel, out)
        if left:
            changes.update({task: row for task, row in first_changes(panel, out / "retry").items() if task in left})
        result["panels"][panel["name"]] = {
            "round": panel["round"], "tasks": tasks, "first_changes": changes,
            "refusal_actions": refusal_actions(panel, out),
            "not_run": [task for task in left if task not in changes],
        }
    os.environ.pop(storage_guard.BATCH_RECEIPT_ENV, None)
    fix_clones()
    result["storage_after"] = storage_guard.run(ROOT, 0.0, fix_clones=False)
    (CHECKS / f"{state}.json").write_text(json.dumps(result, indent=1, sort_keys=True))
    return result


def _shape(change: dict | None) -> tuple | None:
    if change is None:
        return None
    message = re.sub(r"\b\w*\d\w*\b", "#", str(change.get("message", "")))[:120]
    return (change.get("index"), change.get("reason"), tuple(change.get("recorded") or ()),
            tuple(change.get("replayed") or ()), message)


def refused(change: dict | None) -> bool:
    return bool(change) and change.get("reason") == "tool_outcome_changed" and change["replayed"][0] is False


def diff(current: dict, baseline: dict) -> dict[str, list[dict]]:
    report = {"newly_refused": [], "newly_accepted": [], "moved": [], "not_run": []}
    for name, panel in current["panels"].items():
        before = (baseline.get("panels", {}).get(name) or {}).get("first_changes", {})
        report["not_run"] += [f"{name}:{task}" for task in panel.get("not_run", [])]
        for task, change in panel["first_changes"].items():
            old = before.get(task)
            if task not in before or _shape(change) == _shape(old):
                continue
            entry = {"key": f"{name}:{task}:{change.get('index') if change else 'none'}", "now": change, "before": old}
            if refused(change) and not (refused(old) and old.get("index") == change.get("index")):
                report["newly_refused"].append(entry)
            elif refused(old) and not refused(change):
                report["newly_accepted"].append(entry)
            else:
                report["moved"].append(entry)
    return report


def latest_baseline(state: str) -> Path | None:
    results = sorted((path for path in CHECKS.glob("*.json") if path.stem != state and path.name != "panels.json"
                      and path.name != "explained.json"), key=lambda path: path.stat().st_mtime)
    return results[-1] if results else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--panels", type=Path, default=CHECKS / "panels.json")
    parser.add_argument("--baseline", type=Path, help="a result file of another product state (default: newest)")
    parser.add_argument("--explained", type=Path, default=CHECKS / "explained.json")
    parser.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 4))
    parser.add_argument("--reuse", action="store_true", help="reuse this product state's result if it exists")
    args = parser.parse_args(argv)
    panels = json.loads(args.panels.read_text())
    state = product_state()
    existing = CHECKS / f"{state}.json"
    current = json.loads(existing.read_text()) if args.reuse and existing.exists() else run_check(panels, state, args.workers)
    baseline_path = args.baseline or latest_baseline(state)
    print(f"product state {state}; result {existing}")
    for name, panel in current["panels"].items():
        diverged = sum(change is not None for change in panel["first_changes"].values())
        print(f"  {name}: {len(panel['first_changes'])} tasks replayed, {diverged} diverge from the recording, "
              f"not run: {panel.get('not_run') or 'none'}")
        if "refusal_actions" in panel:
            print(f"    replayed refusals by next action: {panel['refusal_actions']}")
    if baseline_path is None:
        print("no baseline result yet; this result is the baseline for the next check")
        return 0
    report = diff(current, json.loads(baseline_path.read_text()))
    explained = json.loads(args.explained.read_text()) if args.explained.exists() else {}
    print(f"baseline {baseline_path.name}")
    for kind in ("newly_refused", "newly_accepted", "moved"):
        print(f"{kind}: {len(report[kind])}")
        for entry in report[kind]:
            note = f"  [explained: {explained[entry['key']]}]" if entry["key"] in explained else ""
            message = (entry["now"] or {}).get("message", "matches the recording")
            print(f"  {entry['key']}: {str(message)[:220]}{note}")
    if report["not_run"]:
        print(f"not run (read their run.log): {report['not_run']}")
    unexplained = [entry["key"] for entry in report["newly_refused"] if entry["key"] not in explained]
    if current.get("storage_after"):
        print("FAIL: the storage guard failed after the replay; read its output above")
        return 1
    if unexplained or report["not_run"]:
        print(f"FAIL: {len(unexplained)} newly refused call(s) without a reason in {args.explained}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
