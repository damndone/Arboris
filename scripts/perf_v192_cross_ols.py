"""Compare Arboris v2 and R or Stata on the same fixed CSV, one diagnostic pair per call."""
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
from perf_v192_cross_guard import guarded_observe, host_resources

ROOT = Path(__file__).resolve().parents[1]
SMOKE = ROOT / "tests/fixtures/v186_families/families.csv"
SMOKE_SHA = "cb8172fbd6c7a4b70a5c524df660480c1e98529ccbe3bfdd10b30748ffa35ad8"
TOLERANCE = 1e-10


def identity(source):
    stat = source.stat()
    return dict(size=stat.st_size, mtime_ns=stat.st_mtime_ns, inode=stat.st_ino, device=stat.st_dev)


def pin_registration(manifest, out):
    """Verify a device-only remount once and preserve original and current identities."""
    raw = manifest.read_bytes()
    item = json.loads(raw)
    source = Path(item["source"])
    current = identity(source)
    registered = item["source_stat"]
    if current != {**registered, "device": current["device"]}:
        raise ValueError("registered source changed beyond device number")
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != item["sha256"] or identity(source) != current or manifest.read_bytes() != raw:
        raise ValueError("registered digest or identity differs")
    item.update(source_stat=current, original_source_stat=registered,
                original_manifest_sha256=hashlib.sha256(raw).hexdigest())
    out.mkdir(parents=True, exist_ok=False)
    with (out / "source.json").open("x") as stream:
        json.dump(item, stream, indent=2)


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


def arboris_worker(method, source, y, regressors):
    import pandas as pd
    sys.path.insert(0, str(ROOT / "backend"))
    from workbench.estimation_v2.linear import fit_linear_frame, fit_ols_inference_frame

    start = time.perf_counter()
    frame = pd.read_csv(source, keep_default_na=False, na_values=["", "NA"], float_precision="round_trip")
    read_time = time.perf_counter() - start
    start = time.perf_counter()
    inference = {}
    if method == "hc3":
        from workbench.inference import standard_errors
        fit = fit_ols_inference_frame(frame, y=y, regressors=regressors)
        inference["standard_errors"] = dict(zip(fit.names, standard_errors(fit.hc3_covariance())))
    else:
        fit = fit_linear_frame(frame, y=y, regressors=regressors)
    fit_time = time.perf_counter() - start
    if method == "hc3":
        manifest = ROOT / "local/native-inference/build-manifest.json"
        inference["inference_build"] = json.loads(manifest.read_text())["build_identity_sha256"]
    receipt = json.loads((ROOT / "local/native-estimation/build-manifest.json").read_text())
    print(json.dumps(dict(rows=len(frame), nobs=len(fit.row_positions), df=fit.residual_df,
                          csv_seconds=read_time, fit_seconds=fit_time,
                          coefficients=dict(zip(fit.names, fit.coefficients)),
                          python=sys.version, pandas=pd.__version__, build=receipt["build_identity_sha256"], **inference),
                     allow_nan=False))


def observe(command, out, engine):
    # wait4 returns the resource usage of this specific child. Logs survive failure.
    with (out / f"{engine}.stdout").open("x") as stdout, (out / f"{engine}.stderr").open("x") as stderr:
        start = time.perf_counter()
        with subprocess.Popen(command, stdout=stdout, stderr=stderr, cwd=out) as worker:
            _, status, usage = os.wait4(worker.pid, 0)
            elapsed = time.perf_counter() - start
            worker.returncode = os.waitstatus_to_exitcode(status)
    return dict(command=command, exit_code=worker.returncode, process_seconds=elapsed,
                process_peak_rss_bytes=usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024))


def read_reference(stdout, method="point"):
    header, *terms = stdout.splitlines()
    rows, nobs, df, read_time, fit_time, version = header.split("\t")
    values = [row.split("\t") for row in terms]
    if len(values) != len({row[0] for row in values}) or any(len(row) != (3 if method == "hc3" else 2) for row in values):
        raise ValueError("unexpected external result fields")
    inference = {"standard_errors": {row[0]: float(row[2]) for row in values}} if method == "hc3" else {}
    return dict(rows=int(rows), nobs=int(nobs), df=int(df), csv_seconds=float(read_time),
                fit_seconds=float(fit_time), version=version,
                coefficients={row[0]: float(row[1]) for row in values}, **inference)


def read_r(stdout):
    """Read the original point-only R worker format."""
    return read_reference(stdout)


def compare(results, expected_rows, regressors, reference_name="r", field="coefficients"):
    terms = ["Intercept", *regressors]
    reference, candidate = results[reference_name], results["arboris"]
    for result in (reference, candidate):
        if (result["rows"] != expected_rows or not 0 < result["nobs"] <= expected_rows
                or result["df"] != result["nobs"] - len(terms) or list(result[field]) != terms):
            raise ValueError("sample dimensions or coefficient terms differ from the specification")
    if reference["nobs"] != candidate["nobs"]:
        raise ValueError("effective sample sizes differ")
    errors = {term: abs(candidate[field][term] - reference[field][term]) for term in terms}
    if not all(math.isfinite(value) for value in errors.values()):
        raise ValueError("nonfinite coefficient difference")
    return errors


def reference_command(name, method, source, roles, out):
    if name == "r":
        rscript = shutil.which("Rscript")
        if not rscript:
            raise RuntimeError("Rscript unavailable")
        return [rscript, "--vanilla", str(Path(__file__).with_suffix(".R").resolve()), method, str(source), *roles]
    executable = os.environ.get("WORKBENCH_STATA", "/Applications/Stata/StataMP.app/Contents/MacOS/stata-mp")
    if not all(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,31}", column) for column in roles):
        raise ValueError("Stata requires simple column names of at most 32 characters")
    (out / "cross.do").symlink_to(Path(__file__).with_suffix(".do").resolve())
    (out / "source.csv").symlink_to(source.resolve())
    return [executable, "-b", "do", "cross.do", method, *roles]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, help="perf_1m OLS source.json, run in a reserved idle window")
    parser.add_argument("--out", required=True, type=Path, help="new evidence directory")
    parser.add_argument("--reference", choices=("r", "stata"), default="r")
    parser.add_argument("--inference", choices=("point", "hc3"), default="point")
    parser.add_argument("--first", choices=("arboris", "r", "stata"), default="arboris")
    parser.add_argument("--pin-only", action="store_true",
                        help="verify the registered input after a device remount, write a new source.json and exit")
    args = parser.parse_args()
    if args.pin_only:
        if args.manifest is None:
            parser.error("--pin-only needs the original manifest")
        require_space(args.out)
        pin_registration(args.manifest, args.out)
        print(args.out / "source.json")
        return 0
    if sys.platform not in ("darwin", "linux"):
        parser.error("per-process wait4 RSS units supported on macOS and Linux")
    if args.first not in ("arboris", args.reference):
        parser.error("--first must be arboris or the selected reference")
    item = registration(args.manifest)
    source = Path(item["source"])
    roles = [item["kwargs"]["y"], *item["kwargs"]["x"]]
    if len(roles) < 2 or len(set(roles)) != len(roles):
        parser.error("requires a dependent variable and distinct predictors")
    if not args.manifest:
        require_space(args.out)
    args.out.mkdir(parents=True, exist_ok=False)
    scripts = [Path(__file__).resolve(), Path(__file__).with_suffix(".R" if args.reference == "r" else ".do").resolve()]
    if args.manifest:
        scripts.extend(Path(__file__).with_name(name) for name in (
            "perf_v192_cross_guard.py", "perf_v192_resource_window.py", "perf_host.py", "perf_evidence.py"))
    report = dict(driver_sha256={path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in scripts},
                  scope="diagnostic OLS", inference=args.inference, status="failed", input=item, runs={},
                  absolute_tolerance=TOLERANCE,
                  commit=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip())
    try:
        baseline = host_resources(args.out) if args.manifest else None
        commands = {"arboris": [sys.executable, str(Path(__file__).resolve()), "_worker",
                                args.inference, str(source), *roles],
                    args.reference: reference_command(args.reference, args.inference, source, roles, args.out)}
        for name in (args.first, args.reference if args.first == "arboris" else "arboris"):
            if identity(source) != item["source_stat"]:
                raise ValueError("input changed before worker")
            if args.manifest:
                require_idle()
                observation = guarded_observe(commands[name], args.out, name, baseline)
            else:
                free = require_space(args.out)
                observation = observe(commands[name], args.out, name)
                observation["free_before_bytes"] = free
            report["runs"][name] = observation
            if observation.get("stop_reason"):
                raise RuntimeError(f"{name}: {observation['stop_reason']}")
            if observation["exit_code"]:
                raise RuntimeError(f"{name} worker exited {observation['exit_code']}")
            stdout = (args.out / f"{name}.stdout").read_text()
            if name == "stata":
                log = (args.out / "cross.log").read_text(errors="replace").split(". do cross.do", 1)[-1]
                if re.search(r"(?m)^r\(\d+\);", log):
                    raise ValueError("Stata returned an error; see cross.log")
                stdout = (args.out / "stata.tsv").read_text()
            observation.update(json.loads(stdout) if name == "arboris" else read_reference(stdout, args.inference))
            if identity(source) != item["source_stat"]:
                raise ValueError("input changed during worker")
        fields = ["coefficients", "standard_errors"] if args.inference == "hc3" else ["coefficients"]
        for field in fields:
            errors = compare(report["runs"], item["rows"], roles[1:], args.reference, field)
            key = "absolute_difference" if field == "coefficients" else "standard_error_absolute_difference"
            report[key] = errors
            if max(errors.values()) > TOLERANCE:
                raise ValueError(f"{field} difference exceeds external tolerance")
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
        arboris_worker(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5:])
    else:
        raise SystemExit(main())
