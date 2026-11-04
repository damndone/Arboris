#!/usr/bin/env python3
"""Reference against the opt-in fast engine on one registered 1M-row family input.

Each observation is a fresh perf_1m.py worker on the registered input (digest checked once,
identity per worker). Five reference calibrations estimate the noise (it must stay below 5%),
then five alternating pairs (fast first, then reference first, ...). Before each observation the
host must be free of other test or benchmark runs; the wait is recorded. Every run tree is
journaled file by file and removed, one active tree at a time. The two engines' estimates must
agree within the declared tolerance; they are not expected to be bit-identical.

    PYTHONPATH=backend .venv/bin/python scripts/perf_fast_engine.py --out local/perf-evidence/<fresh dir>
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from perf_1m import baseline_noise, validate_family_manifest  # noqa: E402
from perf_evidence import finalize_active, require_space  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BUSY_MARKERS = ("-m pytest", "/pytest ", "scripts/perf_1m.py", "perf_native_math.py", "bench_families.py")
IDLE_WAIT_LIMIT_SECONDS = 3600


def other_heavy_runs() -> list[str]:
    rows = subprocess.check_output(["ps", "-Ao", "pid=,command="], text=True).splitlines()
    mine = {os.getpid(), os.getppid()}
    return [row.strip() for row in rows if int(row.split(None, 1)[0]) not in mine
            and any(marker in row for marker in BUSY_MARKERS) and "perf_fast_engine.py" not in row]


def wait_until_idle() -> float:
    started = time.monotonic()
    while other_heavy_runs():
        if time.monotonic() - started > IDLE_WAIT_LIMIT_SECONDS:
            raise SystemExit("host stayed busy for an hour: " + "; ".join(other_heavy_runs())[:500])
        time.sleep(20)
    return time.monotonic() - started


def numbers(signature: dict) -> dict[str, float]:
    out = {}
    for term, row in (signature.get("coefficients") or {}).items():
        for key in ("estimate", "std_error"):
            value = row.get(key)
            if isinstance(value, dict) and "binary64" in value:
                out[f"{term}.{key}"] = float.fromhex(value["binary64"])
    return out


def observe(out: Path, manifest: Path, engine: str, label: str, ledger: Path, commit: str) -> dict:
    require_space(out)
    waited = wait_until_idle()
    active = out / "active"
    command = [sys.executable, "-B", str(ROOT / "scripts/perf_1m.py"), "--case", "iv", "--out", str(active / "worker"),
               "--manifest", str(manifest), "--estimation-engine", engine]
    result = subprocess.run(command, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "backend")},
                            capture_output=True, text=True)
    metrics_path = active / "worker" / "metrics.json"
    if not metrics_path.exists():
        raise SystemExit(f"{label} produced no metrics: {result.stderr[-2000:]}")
    value = json.loads(metrics_path.read_text())
    overlap = other_heavy_runs()
    value.update(label=label, waited_for_idle_seconds=waited, returncode=result.returncode, host_overlap=overlap,
                 version_commit=commit, input_source=json.loads(manifest.read_text())["source"])
    value["retention"] = finalize_active(active, ledger=ledger, record_id=label, metadata=value,
                                         archive_dir=out / "representatives", version=f"v1.9.1-{engine}", case="iv")
    print(json.dumps({key: value[key] for key in ("label", "status", "seconds", "rss_bytes", "run_bytes",
                                                   "waited_for_idle_seconds")}), flush=True)
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=ROOT / "local/perf-inputs/iv/source.json")
    parser.add_argument("--calibrations", type=int, default=5)
    parser.add_argument("--pairs", type=int, default=5)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    validate_family_manifest(args.manifest)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain", "--", "backend", "native", "scripts"],
                                    cwd=ROOT, text=True).strip()
    ledger = out / "journal.jsonl"
    report = {"commit": commit, "dirty_product_files": dirty.splitlines(), "manifest": str(args.manifest),
              "calibration": [], "pairs": []}
    save = lambda: (out / "report.json").write_text(json.dumps(report, indent=2, default=str))
    for index in range(args.calibrations):
        report["calibration"].append(observe(out, args.manifest, "reference", f"calibration-{index}", ledger, commit))
        save()
    for index in range(args.pairs):
        order = ("fast", "reference") if index % 2 == 0 else ("reference", "fast")
        pair = {engine: observe(out, args.manifest, engine, f"pair-{index}-{engine}", ledger, commit) for engine in order}
        report["pairs"].append(pair)
        save()
    noise = baseline_noise(report["calibration"])
    medians = {engine: {metric: statistics.median(pair[engine][metric] for pair in report["pairs"])
                        for metric in ("seconds", "rss_bytes", "run_bytes")} for engine in ("reference", "fast")}
    reference_numbers = numbers(report["pairs"][0]["reference"]["numeric_signature"])
    worst = max(abs(numbers(pair["fast"]["numeric_signature"])[name] - value) / abs(value)
                for pair in report["pairs"] for name, value in reference_numbers.items())
    same_fast_bits = len({json.dumps(pair["fast"]["numeric_signature"], sort_keys=True) for pair in report["pairs"]}) == 1
    failed = [run["label"] for run in report["calibration"] + [r for p in report["pairs"] for r in p.values()]
              if run["status"] != "completed" or run["returncode"] or run["host_overlap"]]
    report["summary"] = {
        "reference_noise": noise, "noise_below_5_percent": all(value < 0.05 for value in noise.values()),
        "medians": medians,
        "speedup": medians["reference"]["seconds"] / medians["fast"]["seconds"],
        "peak_rss_ratio": medians["fast"]["rss_bytes"] / medians["reference"]["rss_bytes"],
        "worst_relative_difference_estimates_and_standard_errors": worst,
        "fast_engine_repeats_its_own_bits": same_fast_bits,
        "failed_or_overlapping_runs": failed,
    }
    save()
    print(json.dumps(report["summary"], indent=2))
    return int(bool(failed) or not report["summary"]["noise_below_5_percent"])


if __name__ == "__main__":
    raise SystemExit(main())
