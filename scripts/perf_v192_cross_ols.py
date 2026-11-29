"""Compare Arboris v2 and base R on the same fixed CSV, one diagnostic pair per call."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time

from perf_evidence import require_space
from perf_host import require_idle

ROOT = Path(__file__).resolve().parents[1]
SMOKE = ROOT / "tests/fixtures/v186_families/families.csv"
SMOKE_SHA = "cb8172fbd6c7a4b70a5c524df660480c1e98529ccbe3bfdd10b30748ffa35ad8"
TOLERANCE = 1e-10


def identity(source):
    stat = source.stat()
    return dict(size=stat.st_size, mtime_ns=stat.st_mtime_ns, inode=stat.st_ino, device=stat.st_dev)


def registration(manifest):
    if manifest:
        item = json.loads(manifest.read_text())
        if item["case"] != "ols" or item["kwargs"]["model_type"] != "ols":
            raise ValueError("requires a registered OLS input")
        source = Path(item["source"])
        if identity(source) != item["source_stat"]:
            raise ValueError("registered source changed")
        if set(item["kwargs"]) != {"model_type", "y", "x"}:
            raise ValueError("requires intercept-inclusive unweighted OLS")
        if not re.fullmatch("[0-9a-f]{64}", item["sha256"]):
            raise ValueError("missing registered SHA-256")
        return item
    with SMOKE.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SMOKE_SHA:
            raise ValueError("smoke fixture changed")
    return dict(source=str(SMOKE), sha256=SMOKE_SHA, rows=240, source_stat=identity(SMOKE),
                kwargs=dict(y="y", x=["x1", "x2"]))


def arboris_worker(source, y, regressors):
    import pandas as pd
    sys.path.insert(0, str(ROOT / "backend"))
    from workbench.estimation_v2.linear import fit_linear_frame

    start = time.perf_counter()
    frame = pd.read_csv(source, keep_default_na=False, na_values=["", "NA"], float_precision="round_trip")
    read_time = time.perf_counter() - start
    start = time.perf_counter()
    fit = fit_linear_frame(frame, y=y, regressors=regressors)
    fit_time = time.perf_counter() - start
    receipt = json.loads((ROOT / "local/native-estimation/build-manifest.json").read_text())
    print(json.dumps(dict(rows=len(frame), nobs=len(fit.row_positions), df=fit.residual_df,
                          csv_seconds=read_time, fit_seconds=fit_time,
                          coefficients=dict(zip(fit.names, fit.coefficients)),
                          python=sys.version, pandas=pd.__version__, build=receipt["build_identity_sha256"]),
                     allow_nan=False))


def observe(command, out, engine):
    # wait4 returns the resource usage of this specific child. Logs survive failure.
    with (out / f"{engine}.stdout").open("x") as stdout, (out / f"{engine}.stderr").open("x") as stderr:
        start = time.perf_counter()
        with subprocess.Popen(command, stdout=stdout, stderr=stderr) as worker:
            _, status, usage = os.wait4(worker.pid, 0)
            elapsed = time.perf_counter() - start
            worker.returncode = os.waitstatus_to_exitcode(status)
    return dict(command=command, exit_code=worker.returncode, process_seconds=elapsed,
                process_peak_rss_bytes=usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024))


def read_r(stdout):
    header, *terms = stdout.splitlines()
    rows, nobs, df, read_time, fit_time, version = header.split("\t")
    values = [row.split("\t") for row in terms]
    return dict(rows=int(rows), nobs=int(nobs), df=int(df), csv_seconds=float(read_time),
                fit_seconds=float(fit_time), version=version,
                coefficients={name: float(value) for name, value in values})


def compare(results, expected_rows, regressors):
    terms = ["Intercept", *regressors]
    reference, candidate = results["r"], results["arboris"]
    for result in (reference, candidate):
        if (result["rows"] != expected_rows or not 0 < result["nobs"] <= expected_rows
                or result["df"] != result["nobs"] - len(terms) or list(result["coefficients"]) != terms):
            raise ValueError("sample dimensions or coefficient terms differ from the specification")
    if reference["nobs"] != candidate["nobs"]:
        raise ValueError("effective sample sizes differ")
    errors = {term: abs(candidate["coefficients"][term] - reference["coefficients"][term]) for term in terms}
    if not all(math.isfinite(value) for value in errors.values()):
        raise ValueError("nonfinite coefficient difference")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, help="perf_1m OLS source.json, run in a reserved idle window")
    parser.add_argument("--out", required=True, type=Path, help="new evidence directory")
    parser.add_argument("--first", choices=("arboris", "r"), default="arboris")
    args = parser.parse_args()
    if sys.platform not in ("darwin", "linux"):
        parser.error("per-process wait4 RSS units supported on macOS and Linux")
    item = registration(args.manifest)
    source = Path(item["source"])
    roles = [item["kwargs"]["y"], *item["kwargs"]["x"]]
    if len(roles) < 2 or len(set(roles)) != len(roles):
        parser.error("requires a dependent variable and distinct predictors")
    require_space(args.out)
    if args.manifest:
        require_idle()
    args.out.mkdir(parents=True, exist_ok=False)
    scripts = [Path(__file__).resolve(), Path(__file__).with_suffix(".R").resolve()]
    report = dict(driver_sha256={path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in scripts},
                  scope="diagnostic OLS point estimates", status="failed", input=item, runs={},
                  absolute_tolerance=TOLERANCE,
                  commit=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip())
    try:
        rscript = shutil.which("Rscript")
        if not rscript:
            raise RuntimeError("Rscript unavailable")
        commands = {"arboris": [sys.executable, str(Path(__file__).resolve()), "_worker"],
                    "r": [rscript, "--vanilla", str(Path(__file__).with_suffix(".R").resolve())]}
        for name in (args.first, "r" if args.first == "arboris" else "arboris"):
            if identity(source) != item["source_stat"]:
                raise ValueError("input changed before worker")
            if args.manifest:
                require_idle()
            free = require_space(args.out)
            observation = observe([*commands[name], str(source), *roles], args.out, name)
            report["runs"][name] = observation
            observation["free_before_bytes"] = free
            if observation["exit_code"]:
                raise RuntimeError(f"{name} worker exited {observation['exit_code']}")
            stdout = (args.out / f"{name}.stdout").read_text()
            observation.update(json.loads(stdout) if name == "arboris" else read_r(stdout))
            if identity(source) != item["source_stat"]:
                raise ValueError("input changed during worker")
        errors = compare(report["runs"], item["rows"], roles[1:])
        report["absolute_difference"] = errors
        if max(errors.values()) > TOLERANCE:
            raise ValueError("coefficient difference exceeds external tolerance")
        report["status"] = "passed"
    except Exception as exc:
        report["error"] = str(exc)
    finally:
        with (args.out / "comparison.json").open("x") as stream:
            json.dump(report, stream, indent=2, allow_nan=False)
    print(args.out / "comparison.json", report["status"])
    return int(report["status"] != "passed")


if __name__ == "__main__":
    if sys.argv[1:2] == ["_worker"]:
        arboris_worker(sys.argv[2], sys.argv[3], sys.argv[4:])
    else:
        raise SystemExit(main())
