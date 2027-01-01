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
from collections import Counter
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

from agent_eval import replay_retention, replay_round  # noqa: E402
from agent_eval.compact_rounds import digest  # noqa: E402
from agent_eval.retest_panels import QR_CERTIFIED  # noqa: E402
import storage_guard  # noqa: E402

BATCH_ESTIMATE_GB = 0.3

CHECKS = ROOT / "local" / "replay-check"
PRODUCT_PATHS = ("backend", "scripts", "pyproject.toml")


def product_state() -> str:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    diff = subprocess.check_output(["git", "diff", "HEAD", "--binary", "--", *PRODUCT_PATHS], cwd=ROOT)
    untracked = subprocess.check_output(["git", "ls-files", "--others", "--exclude-standard", "--", *PRODUCT_PATHS],
                                        cwd=ROOT, text=True).split()
    digest = hashlib.sha256(diff)
    for name in sorted(untracked):
        digest.update(name.encode() + b"\0" + (ROOT / name).read_bytes())
    return f"{head[:12]}-{digest.hexdigest()[:12]}" if diff or untracked else head[:12]


def prepare(panels):
    """Bind the result to the actual records, tapes, data and selection, including untracked recordings."""
    from agent_eval.external import qrdata_fresh, qrdata_subset
    from agent_eval.recorder import recording_file

    for panel in panels:
        if not re.fullmatch(r"[A-Za-z0-9][\w.-]*", panel["name"]):
            raise ValueError("Invalid panel name")
        folder = Path(panel["round"])
        paths = replay_round.eligible_recordings(folder)
        if not paths:
            raise ValueError(f"No eligible tasks in {folder}")
        files = [folder / "run.py"] if (folder / "run.py").exists() else []
        inputs = hashlib.sha256()
        if panel["name"] in {"qr55", "qr-certified-ask"} or any(t.startswith("qrdata.") for t in paths):
            if set(paths) != set(QR_CERTIFIED):
                raise ValueError("Daily replay needs exactly the certified QR panel")
            panel["name"] = "qr-certified-ask"
            data = {task.id: task for task in qrdata_subset() + qrdata_fresh()}
            for name in sorted(paths):
                inputs.update(json.dumps([name, data[name].prompt, data[name].data_path.name]).encode())
                files.append(data[name].data_path)
        for record in paths.values():
            files.extend((record, recording_file(record.parent / "provider_tape.jsonl")))
        panel["tasks"] = sorted(paths)
        for path in sorted(set(files)):
            inputs.update(str(path).encode() + b"\0" + digest(path).encode())
        panel["inputs"] = inputs.hexdigest()
    if not panels or len({p["name"] for p in panels}) != len(panels):
        raise ValueError("Expected unique, nonempty panels")
    return hashlib.sha256(json.dumps(panels, sort_keys=True).encode()).hexdigest()[:16]


def fix_clones() -> None:
    """Byte-identical files left by tests or replays fail the storage guard; clone them before and after a batch."""
    subprocess.run([sys.executable, str(ROOT / "scripts/storage_guard.py"), "--fix-clones"], cwd=ROOT,
                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


def replay_tasks(panel: dict, out: Path, tasks: list[str], workers: int, reason: str, repeat: str) -> dict:
    command = [sys.executable, "-B", str(ROOT / "scripts/agent_eval/replay_round.py"), panel["round"], str(out),
               "--suite", panel.get("suite", "external"), "--workers", str(workers), "--reason", reason,
               "--compare-round", panel.get("compare_round", Path(panel["round"]).name),
               "--repeat-reason", repeat, "--tasks", ",".join(tasks)]
    with open(out.parent / f"{panel['name']}.log", "a") as log:
        code = subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT).returncode
    report = json.loads((out / "replay_report.json").read_bytes())
    failed = set(report["tasks_failed"]) | set(report["transport_failures"])
    if code and not failed:
        raise RuntimeError(f"Replay failed in {out}")
    return {row["task"]: row for row in report["tasks"]
            if row["task"] in tasks and row["task"] not in failed and row["status"] == "ran"}


def replay_panel(panel, out, workers, reason):
    tasks = panel["tasks"]
    rows = replay_tasks(panel, out, tasks, workers, reason,
                        "per-change replay check of the working tree against the recorded panels")
    left = sorted(set(tasks) - rows.keys())
    if left:
        rows.update(replay_tasks(panel, out / "retry", left, workers, reason, "retry of tasks the first pass did not run"))
    totals = Counter()
    for row in rows.values():
        totals.update(row["replayed_refusal_actions"])
    return {**panel, "first_changes": {task: row["first_change"] for task, row in rows.items()},
            "refusal_actions": dict(sorted(totals.items())), "not_run": sorted(set(tasks) - rows.keys())}


def run_check(panels: list[dict], state: str, workers: int) -> dict:
    folder = CHECKS / state
    folder.mkdir(parents=True)
    reason = (f"Per-change replay check of product state {state}: which recorded calls the working tree now "
              "refuses or accepts differently; offline, zero provider calls.")
    result = {"state": state, "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "panels": {}}
    fix_clones()
    receipt = storage_guard.write_batch_receipt(ROOT, folder, BATCH_ESTIMATE_GB)
    os.environ[storage_guard.BATCH_RECEIPT_ENV] = str(receipt)
    try:
        for panel in panels:
            result["panels"][panel["name"]] = replay_panel(panel, folder / panel["name"], workers, reason)
    finally:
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


def baseline_changes(baseline, name, panel):
    previous = baseline.get("panels", {}).get(name)
    if not previous and name == "qr-certified-ask":
        previous = baseline.get("panels", {}).get("qr55")
    before = (previous or {}).get("first_changes", {})
    if not panel.get("inputs"):
        return before
    if not previous or previous.get("not_run") or not set(panel["tasks"]) <= before.keys():
        return None
    if previous.get("inputs"):
        return before if previous["inputs"] == panel["inputs"] else None
    if Path(previous["round"]).parts[-2:] == Path(panel["round"]).parts[-2:]:
        return before


def diff(current: dict, baseline: dict) -> dict[str, list[dict]]:
    report = {"newly_refused": [], "newly_accepted": [], "moved": [], "not_run": []}
    for name, panel in current["panels"].items():
        before = baseline_changes(baseline, name, panel)
        if before is None:
            raise ValueError(f"Incompatible baseline for {name}")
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


def latest_baseline(state: str, current: dict) -> Path | None:
    results = sorted((path for path in CHECKS.glob("*.json") if not path.stem.startswith(state) and path.name != "panels.json"
                      and path.name != "explained.json"), key=lambda path: path.stat().st_mtime)
    for path in reversed(results):
        prior = json.loads(path.read_bytes())
        if (not prior.get("storage_after") and isinstance(prior.get("panels"), dict)
                and all(baseline_changes(prior, name, p) is not None for name, p in current["panels"].items())):
            return path
    return None


def reusable(saved, state, panels):
    if saved["state"] != state or saved["storage_after"] or saved["panels"].keys() != {p["name"] for p in panels}:
        return False
    for panel in panels:
        old = saved["panels"][panel["name"]]
        if (old["not_run"] or old["first_changes"].keys() != set(panel["tasks"])
                or any(old.get(k) != v for k, v in panel.items())):
            return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--panels", type=Path, default=CHECKS / "panels.json")
    parser.add_argument("--baseline", type=Path, help="a result file of another product state (default: newest)")
    parser.add_argument("--explained", type=Path, default=CHECKS / "explained.json")
    parser.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 4))
    parser.add_argument("--reuse", action=argparse.BooleanOptionalAction, default=True,
                        help="reuse a complete check with identical product and inputs")
    args = parser.parse_args(argv)
    panels = json.loads(args.panels.read_text())
    key = f"{product_state()}-{prepare(panels)}"
    state = max(CHECKS.glob(f"{key}*.json"), key=lambda p: p.stat().st_mtime_ns,
                default=CHECKS / f"{key}.json").stem
    existing = CHECKS / f"{state}.json"
    current = None
    if args.reuse and existing.is_file():
        saved = json.loads(existing.read_bytes())
        if reusable(saved, state, panels):
            current = saved
            print("Reusing complete replay")
    if current is None:
        if existing.exists() or (CHECKS / state).exists():
            state = f"{key}-{time.time_ns()}"
            existing = CHECKS / f"{state}.json"
        current = run_check(panels, state, args.workers)
    baseline_path = args.baseline or latest_baseline(key, current)
    print(f"product state {state}; result {existing}")
    for name, panel in current["panels"].items():
        diverged = sum(change is not None for change in panel["first_changes"].values())
        print(f"  {name}: {len(panel['first_changes'])} tasks replayed, {diverged} diverge from the recording, "
              f"not run: {panel.get('not_run') or 'none'}")
        if "refusal_actions" in panel:
            print(f"    replayed refusals by next action: {panel['refusal_actions']}")
    if current["storage_after"] or any(p["not_run"] for p in current["panels"].values()):
        print("FAIL: storage guard or incomplete panel")
        return 1
    if baseline_path is None:
        print("no baseline result yet; this result is the baseline for the next check")
        replay_retention.rotate(ROOT / "local", apply=True)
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
    if unexplained or report["not_run"]:
        print(f"FAIL: {len(unexplained)} newly refused call(s) without a reason in {args.explained}")
        return 1
    replay_retention.rotate(ROOT / "local", apply=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
