"""Pinned, estimator-stage Poisson HC0 attribution on the existing million-row input."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

from perf_evidence import append_record, archive_verified, read_records, snapshot
from perf_host import monitor_host
from perf_v192_cross_guard import guarded_observe, host_resources
from perf_v192_cross_ols import registration
from perf_v192_resource_control import noise_errors, noise_values, paired_interval
from perf_v192_resource_window import host_snapshot, label_sequence

REVISIONS = {"A": "bcf83003d7197da45d4a27133a222d9b511f5cb4",
             "B": "4ae728a67e9e94b5f1347843d9cf99647db86f6d"}
INPUT_SHA = "d7b25e65fa1875e205a31354feba22f5a9988a2647fb20fd232825ce2e9e595d"
METRICS = ("fit_seconds", "rss_bytes", "result_bytes")


def fixed_input(manifest):
    item = registration(manifest)
    if item["sha256"] != INPUT_SHA or item["rows"] != 1_000_000:
        raise ValueError("expected the registered million-row wages input")
    return item


def checkout(repo, lane):
    sha = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
    changes = subprocess.check_output(["git", "-C", repo, "status", "--porcelain", "--", "backend", "native"])
    if sha != REVISIONS[lane] or changes:
        raise ValueError(f"{repo}: expected clean backend/native at {REVISIONS[lane]}")
    if not (repo / ".venv/bin/python").samefile(sys.executable):
        raise ValueError(f"{repo}: use the shared benchmark interpreter")
    return sha


def fit(repo, manifest):
    import pandas as pd
    import numpy as np
    import scipy
    sys.path.insert(0, str(repo / "backend"))
    from workbench.engine.inference_kernels import recorded_inference_kernel
    from workbench.estimation_v2.poisson_product import resolve_poisson

    source = fixed_input(manifest)
    frame = pd.read_csv(source["source"], usecols=["tenure", "experience"])
    if len(frame) != source["rows"] or frame["tenure"].dtype.kind not in "iu" or frame["tenure"].min() < 0:
        raise ValueError("invalid count sample")
    ctx = SimpleNamespace(requested_model_type="poisson", exposure_col=None, data=SimpleNamespace(frame=frame),
                          artifacts={"_covariance": "robust", "_normalized_y": "tenure", "_poisson_x": ["experience"]})
    fitter = resolve_poisson(ctx)
    env = SimpleNamespace(checkpoint=lambda: None)
    start = time.perf_counter()
    model, result, fitted = fitter(ctx, env)
    elapsed = time.perf_counter() - start
    kernel = recorded_inference_kernel(ctx, model)
    if (fitted.nobs != source["rows"] or result["engine"] != "arboris-estimation"
            or result["covariance_estimator"] != "HC0"):
        raise ValueError("unexpected engine, policy or estimation sample")

    # Keep compact numerical products. Hash every fitted value and residual directly from array storage.
    science = {"result": result, "kernel": kernel,
               "array_sha256": {key: hashlib.sha256(getattr(fitted, key)).hexdigest()
                                for key in ("params", "bse", "pvalues", "fittedvalues", "resid")}}
    encoded = json.dumps(science, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    Path("science.json").write_bytes(encoded)
    builds = {}
    for name in ("estimation", "inference"):
        build = json.loads((repo / f"local/native-{name}/build-manifest.json").read_bytes())
        builds[name] = {"identity": build["build_identity_sha256"], "binary": build["binary_sha256"]}
    print(json.dumps({"fit_seconds": elapsed, "science_sha256": hashlib.sha256(encoded).hexdigest(),
                      "result_bytes": len(encoded), "builds": builds, "input_sha256": INPUT_SHA,
                      "environment": [sys.version, pd.__version__, np.__version__, scipy.__version__]}))


def campaign(args):
    repos = {"A": args.baseline.resolve(), "B": args.candidate.resolve()}
    fixed_input(args.manifest)
    for lane, repo in repos.items():
        checkout(repo, lane)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    ledger = out / "journal.jsonl"
    rows = {}
    labels = label_sequence("default", 5, 5)
    baseline = None
    for label in labels:
        lane = label[0]
        destination = out / label
        destination.mkdir()
        command = [sys.executable, str(Path(__file__).resolve()), "--worker", str(repos[lane]),
                   "--manifest", str(args.manifest.resolve())]
        metadata = dict(label=label, revision=REVISIONS[lane], input_sha256=INPUT_SHA)
        try:
            checkout(repos[lane], lane)
            preflight = host_snapshot(destination)
            metadata["preflight"] = preflight
            if preflight.get("errors") or preflight.get("other_heavy_runs"):
                raise RuntimeError("host could not be observed or is busy")
            compilers = {"cargo", "rustc", "clang", "clang++", "swiftc", "swift-frontend"}
            for process in preflight["cpu_processes"].splitlines():
                command = process.strip().split(None, 3)[-1]
                if Path(command).name in compilers:
                    raise RuntimeError(f"concurrent compiler: {command}")
            if baseline is None:
                baseline = host_resources(out)
            pressure = subprocess.check_output(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], text=True)
            metadata["memory_pressure_level"] = pressure.strip()
            if pressure.strip() != "1":
                raise RuntimeError(f"host memory pressure level {pressure.strip()}")
            with monitor_host(destination / "occupancy.jsonl") as monitor:
                usage = guarded_observe(command, destination, "worker", baseline, monitor=monitor)
            metadata.update(usage=usage, host=monitor.summary)
            if usage.get("stop_reason") or usage["exit_code"] != 0 or not monitor.summary["valid"]:
                raise RuntimeError("worker or host observation failed")
            checkout(repos[lane], lane)
            fixed_input(args.manifest)
            row = json.loads((destination / "worker.stdout").read_bytes())
            science = (destination / "science.json").read_bytes()
            if len(science) != row["result_bytes"] or hashlib.sha256(science).hexdigest() != row["science_sha256"]:
                raise ValueError("invalid numerical receipt")
            rows[label] = row | {"rss_bytes": usage["process_peak_rss_bytes"]}
            metadata.update(rows[label])
            first = rows[labels[0]]
            if any(row[key] != first[key] for key in ("science_sha256", "environment")):
                raise ValueError("scientific result or environment changed")
            previous = [r for key, r in rows.items() if key.startswith(lane)]
            if any(r["builds"] != row["builds"] for r in previous):
                raise ValueError("build changed during campaign")
            if label == labels[4]:
                reasons = noise_errors("calibration", noise_values(list(rows.values()), METRICS))
                if reasons:
                    raise RuntimeError(", ".join(reasons))
        except BaseException as exc:
            metadata["failure"] = repr(exc)
            raise
        finally:
            record = snapshot(destination, record_id=label, metadata=metadata)
            append_record(ledger, record)
            if read_records(ledger)[-1]["record_id"] != label:
                raise RuntimeError("unverified journal")
        if label in (labels[0], "B1"):
            archive_verified(destination, out / f"{lane}-representative.tar.gz", record["files"])

    summary = {}
    for metric in METRICS:
        summary[metric] = paired_interval([rows[f"B{i}"][metric] / rows[f"A{i}"][metric] for i in range(1, 6)])
    groups = {"paired_A": [rows[f"A{i}"] for i in range(1, 6)], "paired_B": [rows[f"B{i}"] for i in range(1, 6)],
              "all_A": [row for label, row in rows.items() if label.startswith("A")]}
    noise = {name: noise_values(values, METRICS) for name, values in groups.items()}
    errors = [error for name, values in noise.items() for error in noise_errors(name, values)]
    (out / "summary.json").write_text(json.dumps(dict(intervals=summary, noise=noise, noise_failures=errors), indent=2))
    return int(bool(errors) or any(value["status"] != "pass" for value in summary.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.worker:
        fit(args.worker.resolve(), args.manifest)
    elif args.baseline and args.candidate and args.out:
        sys.exit(campaign(args))
    else:
        parser.error("supply --baseline, --candidate and --out")
