"""Alternating A/B runs of ``perf_agent_turn_replay.py`` on fixed recorded tasks.

Each run is a fresh process on an exported source tree (``git archive <commit> backend``).
Calibration runs of A come first, then strictly alternating A, B pairs. Every raw
summary is kept as one JSON line in ``<out>/runs.jsonl``, failed runs included; a run
does not start below the free-disk floor. Other Python processes and the load average
are recorded with each run, since other sessions may share the machine.

    .venv/bin/python scripts/perf_agent_turn_ab.py --out <folder> --provider <json> \
        --a before=<tree>/backend --b after=<tree>/backend --task 403=<task dir> --pairs 5
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
FREE_FLOOR_BYTES = 5 * 1024 ** 3


def _other_python_processes() -> list[str]:
    listing = subprocess.run(["ps", "-Ao", "pid,pcpu,command"], capture_output=True, text=True).stdout
    return [line.strip()[:160] for line in listing.splitlines()[1:]
            if "python" in line.lower() and str(os.getpid()) not in line.split()[:1]
            and "perf_agent_turn" not in line]


def _one(out: Path, label: str, backend: Path, task: str, task_dir: Path, provider: Path, ordinal: int,
         phase: str) -> dict:
    free = shutil.disk_usage(out).free
    record = {"ordinal": ordinal, "phase": phase, "label": label, "task": task, "backend": str(backend),
              "free_bytes_before": free, "load_average": os.getloadavg(),
              "other_python_processes": _other_python_processes(), "started_at": time.time()}
    if free < FREE_FLOOR_BYTES:
        record["status"] = "not_started_low_disk"
        return record
    work = out / "work" / f"{ordinal:03d}-{task}-{label}"
    summary_path = out / "summaries" / f"{ordinal:03d}-{task}-{label}.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    result = subprocess.run([sys.executable, "-W", "ignore", str(ROOT / "scripts" / "perf_agent_turn_replay.py"),
                             "--backend", str(backend), "--task-dir", str(task_dir), "--work", str(work),
                             "--provider", str(provider), "--out", str(summary_path)],
                            capture_output=True, text=True, cwd=ROOT, env={**os.environ, "PYTHONPATH": ""})
    record.update(process_wall_s=time.perf_counter() - started, returncode=result.returncode,
                  stderr_tail=result.stderr[-2000:])
    if result.returncode == 0:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        record.update(status="ok", summary=summary)
    else:
        record["status"] = "failed"
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--provider", type=Path, required=True)
    parser.add_argument("--a", required=True, help="label=backend directory (baseline)")
    parser.add_argument("--b", required=True, help="label=backend directory (candidate)")
    parser.add_argument("--task", action="append", required=True, help="name=recorded task directory")
    parser.add_argument("--calibration", type=int, default=5)
    parser.add_argument("--pairs", type=int, default=5)
    args = parser.parse_args()
    (a_label, a_backend), (b_label, b_backend) = [(item.split("=", 1)[0], Path(item.split("=", 1)[1]).resolve())
                                                  for item in (args.a, args.b)]
    tasks = [(item.split("=", 1)[0], Path(item.split("=", 1)[1])) for item in args.task]
    args.out.mkdir(parents=True, exist_ok=True)
    journal = args.out / "runs.jsonl"
    ordinal = sum(1 for _ in journal.open()) if journal.exists() else 0
    schedule = [("calibration", a_label, a_backend)] * args.calibration
    for _ in range(args.pairs):
        schedule += [("pair", a_label, a_backend), ("pair", b_label, b_backend)]
    for phase, label, backend in schedule:
        for task, task_dir in tasks:
            record = _one(args.out, label, backend, task, task_dir, args.provider, ordinal, phase)
            with journal.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            ordinal += 1
            summary = record.get("summary") or {}
            print(f"{record['ordinal']:3d} {phase:11s} {label:8s} {task:5s} {record['status']:8s} "
                  f"step_median_ms={summary.get('step_nonmodel_ms_median')} "
                  f"turn_nonmodel_s={summary.get('turn_nonmodel_s_total')}", flush=True)
            if record["status"] == "not_started_low_disk":
                return
    rows = [json.loads(line) for line in journal.open()]
    report = {}
    for task, _ in tasks:
        for label in (a_label, b_label):
            for phase in ("calibration", "pair"):
                done = [row["summary"] for row in rows if row["task"] == task and row["label"] == label
                        and row["phase"] == phase and row["status"] == "ok"]
                if done:
                    step = [item["step_nonmodel_ms_median"] for item in done]
                    turn = [item["turn_nonmodel_s_total"] for item in done]
                    report[f"{task}/{label}/{phase}"] = {
                        "runs": len(done), "step_median_ms": statistics.median(step), "step_min_ms": min(step),
                        "step_max_ms": max(step), "turn_nonmodel_s_median": statistics.median(turn),
                        "turn_nonmodel_s_min": min(turn), "turn_nonmodel_s_max": max(turn)}
    (args.out / "report.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
