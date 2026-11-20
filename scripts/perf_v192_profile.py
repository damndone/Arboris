"""R00 diagnostic profile of real workflows on fixed, checked-in v1.9.1 input bytes.

Run from the worktree root, in a coordinator-announced quiet period. A distinct child
per case leaves product code, native builds and worker environment untouched. Profiling
attributes CPU and sampled live allocation sites; these times are ineligible for gates.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import importlib.util
import json
from pathlib import Path
import platform
import resource
import shutil
import subprocess
import sys
import threading
import time
import traceback
import tracemalloc

from perf_evidence import (MIN_FREE_BYTES, archive_verified, create_active_project, digest,
                           finalize_active, inventory, retain_worker_logs)
from perf_host import monitored_worker, require_idle
from perf_v192_profile_cases import CASES, tabular_operations

ROOT = Path.cwd().resolve()  # Run the collector from the baseline product checkout.
sys.path.insert(0, str(ROOT / "backend"))
RESERVE = 500_000_000
RELEASE = "10e3a175bd68990b35767e3d6079b14588cca73e"


def write_new(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, sort_keys=True, indent=2, ensure_ascii=False)
        stream.write("\n")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def release_trees():
    trees = {}
    for name in ("backend", "native"):
        actual = git("rev-parse", f"HEAD:{name}").decode().strip()
        expected = git("rev-parse", f"{RELEASE}:{name}").decode().strip()
        if actual != expected:
            raise ValueError(f"{name} tree differs from v1.9.1")
        trees[name] = {"release": expected, "measured": actual}
    if git("status", "--porcelain", "--untracked-files=all", "--", "backend", "native"):
        raise ValueError("uncommitted product changes")
    return trees


def registered_input(source, expected):
    actual = digest(source)
    if actual != expected:
        raise ValueError(f"fixture digest mismatch: {source}")
    stamp = source.stat()
    return {"sha256": actual, "bytes": stamp.st_size, "inode": stamp.st_ino, "mtime_ns": stamp.st_mtime_ns}


def fixed_inputs(cases=CASES):
    paths = sorted({path for case in cases.values() for path in [case["source"], *case.get("auxiliary", [])]})
    return {name: registered_input(ROOT / name, hashlib.sha256(git("show", f"{RELEASE}:{name}")).hexdigest())
            for name in paths}


def product_identity():
    from workbench import native_build

    modules = {}
    for name in ("workbench", "workbench.orchestrator", "workbench.native_build"):
        filename = Path(importlib.util.find_spec(name).origin).resolve()
        if not filename.is_relative_to(ROOT / "backend/workbench"):
            raise ValueError(f"{name} resolved outside the registered product checkout")
        modules[name] = str(filename)
    builds = {}
    for name in native_build.MODULES:
        module = ROOT / "native" / name
        output = native_build.default_output(module)
        for variant in native_build.variants(module):
            record = native_build.verify_build(module, output, variant=variant)
            builds[f"{name}:{variant}"] = {k: record[k] for k in
                                           ("build_identity_sha256", "binary", "binary_sha256", "source_sha256")}
    return {"commit": git("rev-parse", "HEAD").decode().strip(), "product_root": str(ROOT),
            "product_trees": release_trees(), "module_paths": modules, "native_builds": builds}


def host_preflight(out):
    remaining = shutil.disk_usage(out).free
    if remaining <= MIN_FREE_BYTES + RESERVE:
        raise RuntimeError(f"insufficient free disk: {remaining} bytes")
    commands = {"data_volume": ["df", "-k", "/System/Volumes/Data"],
                "vm_volume": ["df", "-k", "/System/Volumes/VM"],
                "swap": ["sysctl", "vm.swapusage"], "vm_stat": ["vm_stat"]}
    return {"free_bytes": remaining, **{name: subprocess.check_output(command, text=True)
                                       for name, command in commands.items()}}


def site(filename):
    if "/backend/workbench/" in filename:
        return "backend/workbench/" + filename.split("/backend/workbench/", 1)[1]
    if "/site-packages/" in filename:
        return "package:" + filename.split("/site-packages/", 1)[1].split("/")[0]
    if filename == "~":
        return "builtin/native"
    return "other"


def record_snapshot(peaks, rows):
    current = Counter()
    for label, number in rows:
        current[label] += number
    for label, number in current.items():
        peaks[label] = max(peaks.get(label, 0), number)


@contextmanager
def observation(*, service_threads=False):
    """Charge exclusive Python frames using only the CPU clock of their owning thread.

    Native work on the calling thread stays charged to its Python call site. Other
    native threads and child processes never enter these source-level counters.
    """
    peaks, moments, errors = {}, [], []
    stop = threading.Event()
    started = time.perf_counter()

    def sample():
        observed = time.perf_counter() - started
        snapshot = tracemalloc.take_snapshot()
        rows = ((site(stat.traceback[0].filename), stat.size) for stat in snapshot.statistics("filename"))
        record_snapshot(peaks, rows)
        moments.append({"taken_at_s": observed, "grouped_at_s": time.perf_counter() - started})

    def periodic():
        try:
            for delay in (.15, .45, 1.25):
                if stop.wait(delay):
                    break
                sample()
        except Exception as exc:
            errors.append(str(exc))

    if sys.getprofile() is not None or (service_threads and threading.getprofile() is not None):
        raise ValueError("an existing profiler owns these threads")
    main_ident = threading.get_ident()
    active = True
    state = threading.local()
    main_ns, service_ns, calls = Counter(), Counter(), Counter()
    names = {}

    def clock(frame, event, _):
        if not active or event not in ("call", "return"):
            return
        entered = time.thread_time_ns()
        main = threading.get_ident() == main_ident
        if not main and not service_threads:
            return
        previous = getattr(state, "previous", None)
        if previous is not None:
            (main_ns if main else service_ns)[previous] += entered - state.last_ns
        following = frame if event == "call" else frame.f_back
        state.previous = None
        if following is not None:
            filename = following.f_code.co_filename
            if filename not in names:
                names[filename] = site(filename)
            state.previous = names[filename]
            if main and event == "call":
                calls[state.previous] += 1
        state.last_ns = time.thread_time_ns()

    tracemalloc.start(1)
    sampler = threading.Thread(target=periodic, daemon=True)
    sampler.start()
    process_start = time.process_time_ns()
    main_start = time.thread_time_ns()
    if service_threads:
        threading.setprofile(clock)
    sys.setprofile(clock)
    result = {}
    try:
        yield result
    finally:
        active = False
        sys.setprofile(None)
        if service_threads:
            threading.setprofile(None)
        main_cpu = time.thread_time_ns() - main_start
        process_cpu = time.process_time_ns() - process_start
        elapsed = time.perf_counter() - started
        stop.set()
        sampler.join()
        peak = tracemalloc.get_traced_memory()[1]
        sample()
        tracemalloc.stop()
        if (any(v < 0 for counts in (main_ns, service_ns) for v in counts.values())
                or sum(main_ns.values()) > main_cpu or main_cpu > process_cpu
                or sum(main_ns.values()) + sum(service_ns.values()) > process_cpu):
            errors.append("CPU attribution violates thread/process conservation")
        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        result.update(elapsed_s=elapsed, process_cpu_s=process_cpu/1e9, main_thread_cpu_s=main_cpu/1e9,
                      main_self_cpu_s={k: v/1e9 for k, v in main_ns.items()},
                      service_self_cpu_s={k: v/1e9 for k, v in service_ns.items()},
                      main_calls=calls, sampled_live_bytes=peaks, snapshot_seconds=moments,
                      traced_peak_bytes=peak, ru_maxrss=usage, attribution_errors=errors,
                      rss_bytes=usage if platform.system() == "Darwin" else usage*1024)


def observe(work, *, service_threads=False):
    with observation(service_threads=service_threads) as measured:
        try:
            output, error = work(), None
        except Exception:
            output, error = {}, traceback.format_exc()
    if measured["attribution_errors"]:
        error = (error or "") + str(measured["attribution_errors"])
    return {**measured, "status": "failed" if error else "completed", "error": error, "result": output}


def worker(case, out):
    from workbench.orchestrator import run_workflow

    manifest = json.loads((out / "registration.json").read_text())
    spec = CASES[case]
    source = ROOT / spec["source"]
    stamp = source.stat()
    identity = manifest["inputs"][spec["source"]]
    if (stamp.st_ino, stamp.st_mtime_ns, stamp.st_size) != (identity["inode"], identity["mtime_ns"], identity["bytes"]):
        raise ValueError("registered input changed since preflight")
    active = out / "active"
    active.mkdir(exist_ok=False)
    project = create_active_project(active)
    results = {}

    def run():
        outcome = run_workflow(project.root, [source], **spec["kwargs"])
        run_root = project.root / "runs" / outcome["run_id"]
        results["run_root"] = str(run_root)
        if outcome["status"] != "completed":
            raise ValueError(f"{outcome['status']}: {(run_root / 'errors.json').read_text()[:1800]}")
        if case == "ols-io":
            results["operations"] = tabular_operations(project.root, outcome["run_id"])
        return {"run_id": outcome["run_id"]}

    measured = observe(run)
    run_root = Path(results.get("run_root", str(project.root)))
    principal = {}
    for path in sorted((run_root / "model_results").glob("*.json")):
        value = json.loads(path.read_text())
        if isinstance(value, dict) and "coefficients" in value:
            principal[path.name] = {k: value[k] for k in ("coefficients", "nobs") if k in value}
    measured.update(case=case, commit=manifest["commit"], input_source=str(source), input_sha256=identity["sha256"],
                    run_root=str(run_root), principal=principal, operations=results.get("operations"),
                    run_bytes=sum(p.stat().st_size for p in run_root.rglob("*") if p.is_file()))
    write_new(out / f"{case}.json", measured)
    return int(measured["status"] != "completed")


def campaign(out, cases, *, definitions=CASES, worker_script=__file__):
    out = out.resolve()
    require_idle()
    host = host_preflight(out.parent if out.parent.exists() else ROOT)
    out.mkdir(parents=True, exist_ok=False)
    product = product_identity()
    trees = product["product_trees"]
    scripts = {Path(__file__), Path(__file__).with_name("perf_v192_profile_cases.py"), Path(worker_script)}
    workloads = {case: definitions[case] for case in cases}
    reg = {**product, "input_release": RELEASE, "inputs": fixed_inputs(workloads),
           "cases": workloads, "host": host, "time_acceptance_eligible": False,
           "collector_sha256": {p.name: digest(p) for p in scripts},
           "cpu_scope": "exclusive main-thread CPU by file; process CPU includes all threads and observers",
           "allocation_scope": "sampled live Python/tracemalloc-registered NumPy allocation sites; foreign allocations uncounted"}
    write_new(out / "registration.json", reg)
    for case in cases:
        require_idle()
        write_new(out / f"{case}-preflight.json", host_preflight(out))
        command = [sys.executable, str(worker_script), "worker", "--out", str(out), "--case", case]
        code, stdout, stderr, host = monitored_worker(command, out / f"{case}-host.jsonl", cwd=ROOT, timeout=150)
        (out / f"{case}.log").write_text(stdout + stderr)
        write_new(out / f"{case}-host.json", host)
        if (release_trees() != trees or git("rev-parse", "HEAD").decode().strip() != reg["commit"]
                or any(digest(p) != reg["collector_sha256"][p.name] for p in scripts)):
            raise ValueError("source changed during capture; preserving active tree")
        path = out / f"{case}.json"
        if not path.is_file():
            raise RuntimeError(f"{case}: worker exit {code}; preserving active tree")
        measured = json.loads(path.read_text())
        metadata = {key: measured[key] for key in ("case", "commit", "input_source", "input_sha256", "principal",
                    "run_root", "run_bytes", "ru_maxrss", "status", "error")}
        metadata.update(seconds=measured["elapsed_s"], tracemalloc_peak_bytes=measured["traced_peak_bytes"],
                        raw_profile_sha256=digest(path), host_trace_sha256=host["sha256"])
        active = out / "active"
        retain_worker_logs(active, out / "logs" / case)
        if code or not host["valid"]:
            # A failed run also keeps the full reproducible product, even if no model could be registered.
            archive_verified(active, out / "failed" / f"{case}.tar.gz", inventory(active))
        retained = finalize_active(active, ledger=out / "measurements.jsonl", record_id=case, metadata=metadata,
                                   archive_dir=out / "representatives", version="v191-diagnostic", case=case)
        print(f"{case}: {measured['status']}, {measured['elapsed_s']:.3f}s traced, {retained['recorded_files']} files", flush=True)
        if not host["valid"]:
            raise RuntimeError(f"{case}: incomplete quiet host trace; preserved evidence and stopped")
    return int(any(json.loads((out / f"{case}.json").read_text())["status"] != "completed" for case in cases))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("identity", "inputs", "run", "worker"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--case", nargs="+", choices=CASES, dest="cases")
    args = parser.parse_args()
    if args.action == "identity":
        print(json.dumps(product_identity(), indent=2))
    elif args.action == "inputs":
        print(json.dumps(fixed_inputs(), indent=2))
    elif not args.out:
        parser.error("measurement requires --out")
    elif args.action == "worker":
        if not args.cases or len(args.cases) != 1:
            parser.error("worker requires one --case")
        raise SystemExit(worker(args.cases[0], args.out))
    else:
        raise SystemExit(campaign(args.out, args.cases or list(CASES)))
