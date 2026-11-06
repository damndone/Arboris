#!/usr/bin/env python3
"""Fresh-process A/B for the export and result-serialization paths.

One worker per measurement, never a reused process: each reads the registered
1,000,000-row OLS input (or the 200,000-row Cox input) by reference, runs one
case, and prints elapsed seconds, peak RSS, the digest of every byte the case
writes and the principal numbers. The driver alternates baseline and candidate
checkouts after baseline-only calibration, keeps every raw measurement, and
refuses to start below the disk floor or while another test or perf run is
active.

    PYTHONPATH=backend .venv/bin/python scripts/perf_native_io.py \\
        --baseline local/ab-baseline-a6f22557 --candidate . \\
        --out local/perf-evidence/native-io-20261103/ab --refuse-concurrent
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import shutil
import subprocess
import sys
import time
from pathlib import Path

CASES = ("ols_contract", "export_dta", "export_csv", "export_preview_dta", "cox_report", "ols_workflow")
INPUTS = Path("/Users/jiayuanren/项目规划/.worktrees/workbench-v1.9.1/local/perf-inputs")
MIN_FREE_BYTES = 5 * 1024**3


def _registered(case: str) -> tuple[Path, dict]:
    manifest = json.loads((INPUTS / case / "source.json").read_text())
    source = Path(manifest["source"])
    stat = source.stat()
    if stat.st_size != manifest["source_stat"]["size"] or stat.st_mtime_ns != manifest["source_stat"]["mtime_ns"]:
        raise SystemExit(f"registered input {source} changed since it was registered")
    return source, manifest


def _peak_rss_mib() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024**2


def _digest_tree(root: Path) -> dict[str, dict[str, object]]:
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            with path.open("rb") as stream:
                files[str(path.relative_to(root))] = {
                    "bytes": path.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    return files


def _ols_run(scratch: Path):
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    source, manifest = _registered("ols")
    project = create_project(scratch, "native-io")
    outcome = run_workflow(project.root, [source], mode="auto", **manifest["kwargs"])
    assert outcome["status"] == "completed", outcome
    return project.root, outcome["run_id"]


def worker(case: str, scratch: Path) -> dict:
    import numpy as np
    import pandas as pd

    scratch.mkdir(parents=True)
    result: dict = {"case": case}
    if case == "ols_contract":
        from workbench.econometrics.runner import run_ols

        source, manifest = _registered("ols")
        frame = pd.read_csv(source)
        kwargs = manifest["kwargs"]
        started = time.perf_counter()
        fitted_result, _ = run_ols(frame, y=kwargs["y"], x=kwargs["x"], robust=True, model_id="ols_1",
                                   dataset_snapshot={"upload_sha256": manifest["sha256"], "model_input_artifact": "a"})
        result["elapsed"] = time.perf_counter() - started
        text = json.dumps(fitted_result, indent=2, ensure_ascii=False)
        result["outputs"] = {"result.json": {"bytes": len(text.encode()), "sha256": hashlib.sha256(text.encode()).hexdigest()}}
        result["numbers"] = {key: fitted_result[key] for key in fitted_result if key.endswith("_fingerprint")}
        result["numbers"]["coefficients"] = {term: [c["estimate"], c["std_error"]]
                                             for term, c in fitted_result["coefficients"].items()}
    elif case in {"export_dta", "export_csv", "export_preview_dta"}:
        from workbench.services.data_export import export_dataset, preview_export

        root, run_id = _ols_run(scratch / "project")
        fmt = "dta" if case.endswith("dta") else "csv"
        started = time.perf_counter()
        if case == "export_preview_dta":
            summary = preview_export(root, run_id, "stage:raw", {"format": fmt})
            result["elapsed"] = time.perf_counter() - started
            text = json.dumps(summary, sort_keys=True)
            result["outputs"] = {"preview.json": {"bytes": len(text), "sha256": hashlib.sha256(text.encode()).hexdigest()}}
        else:
            exported = export_dataset(root, run_id, "stage:raw", {"format": fmt})
            result["elapsed"] = time.perf_counter() - started
            folder = root / "runs" / run_id / "exports" / "data"
            result["outputs"] = _digest_tree(folder)
            result["numbers"] = {"artifact_id": exported["artifact_id"]}
            if fmt == "dta":
                # Stata stamps the minute the file was written; the rest must match byte for byte.
                for name, info in list(result["outputs"].items()):
                    if name.endswith(".dta"):
                        raw = bytearray((folder / name).read_bytes())
                        at = raw.index(b"<timestamp>") + len(b"<timestamp>")
                        raw[at + 1: at + 1 + raw[at]] = b"x" * raw[at]
                        info["sha256_without_timestamp"] = hashlib.sha256(raw).hexdigest()
                result["outputs"] = {k: v for k, v in result["outputs"].items() if not k.endswith(".report.json")}
    elif case == "cox_report":
        from workbench.orchestrator import run_workflow
        from workbench.projects import create_project

        source, manifest = _registered("cox")
        project = create_project(scratch / "project", "native-io")
        started = time.perf_counter()
        outcome = run_workflow(project.root, [source], mode="auto", **manifest["kwargs"])
        result["elapsed"] = time.perf_counter() - started
        run_root = project.root / "runs" / outcome["run_id"]
        result["outputs"] = {name: info for name, info in _digest_tree(run_root).items()
                             if name.endswith(".json") and "survival" in name or name == "diagnostic_summary.json"}
        result["stages"] = json.loads((run_root / "run_manifest.json").read_text()).get("stage_timings") \
            if (run_root / "run_manifest.json").exists() else None
    elif case == "ols_workflow":
        started = time.perf_counter()
        root, run_id = _ols_run(scratch / "project")
        result["elapsed"] = time.perf_counter() - started
        model = root / "runs" / run_id / "model_results"
        result["outputs"] = _digest_tree(model)
        result["run_bytes"] = sum(path.stat().st_size for path in (root / "runs" / run_id).rglob("*") if path.is_file())
    else:
        raise SystemExit(f"unknown case {case}")
    result["peak_rss_mib"] = _peak_rss_mib()
    return result


def _active_processes() -> list[str]:
    listing = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    mine = {str(os.getpid()), str(os.getppid())}
    busy = []
    for line in listing.splitlines():
        pid, _, command = line.strip().partition(" ")
        if pid in mine or "perf_native_io.py" in command and "--worker" in command:
            continue
        if any(token in command for token in ("pytest", "perf_1m.py", "perf_native_math.py", "perf_native_io.py",
                                              "agent_eval", "release_gate")):
            busy.append(line.strip()[:160])
    return busy


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def driver(args) -> int:
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    log = out / "measurements.jsonl"
    checkouts = {"baseline": args.baseline.resolve(), "candidate": args.candidate.resolve()}
    python = Path(sys.executable)

    def run(label: str, case: str, sequence: int) -> dict:
        if _free_bytes(out) < MIN_FREE_BYTES:
            raise SystemExit(f"free disk {_free_bytes(out) / 1024**3:.1f} GiB is below the 5 GiB floor; not starting")
        busy = _active_processes()
        if busy and args.refuse_concurrent:
            raise SystemExit("other heavy runs are active:\n" + "\n".join(busy))
        repo = checkouts[label]
        scratch = out / "active-run"
        if scratch.exists():
            shutil.rmtree(scratch)
        env = {**os.environ, "PYTHONPATH": str(repo / "backend")}
        started = time.time()
        completed = subprocess.run([str(python), str(repo / "scripts/perf_native_io.py"), "--worker", case,
                                    "--scratch", str(scratch)], cwd=repo, env=env, capture_output=True, text=True)
        record = {"label": label, "case": case, "sequence": sequence, "started": started,
                  "commit": subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                                           text=True).stdout.strip(),
                  "returncode": completed.returncode, "concurrent": busy,
                  "free_bytes_before": _free_bytes(out)}
        if completed.returncode == 0:
            record.update(json.loads(completed.stdout.strip().splitlines()[-1]))
        else:
            record["stderr_tail"] = completed.stderr[-4000:]
        if scratch.exists():
            record["scratch_bytes"] = sum(p.stat().st_size for p in scratch.rglob("*") if p.is_file())
            record["scratch_files"] = len([p for p in scratch.rglob("*") if p.is_file()])
        with log.open("a") as stream:
            stream.write(json.dumps(record, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        if scratch.exists():
            shutil.rmtree(scratch)
        print(f"{label:9s} {case:20s} {record.get('elapsed', float('nan')):8.3f}s "
              f"rss {record.get('peak_rss_mib', float('nan')):7.0f} MiB rc={completed.returncode}", flush=True)
        return record

    sequence = 0
    for case in args.cases:
        for _ in range(args.calibration):
            sequence += 1
            run("baseline", case, sequence)
        for pair in range(args.pairs):
            order = ("baseline", "candidate") if pair % 2 == 0 else ("candidate", "baseline")
            for label in order:
                sequence += 1
                run(label, case, sequence)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--worker", choices=CASES)
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--calibration", type=int, default=5)
    parser.add_argument("--pairs", type=int, default=5)
    parser.add_argument("--refuse-concurrent", action="store_true")
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(args.worker, args.scratch.resolve()), sort_keys=True))
        return 0
    if not (args.baseline and args.candidate and args.out):
        parser.error("--baseline, --candidate and --out are required")
    return driver(args)


if __name__ == "__main__":
    raise SystemExit(main())
