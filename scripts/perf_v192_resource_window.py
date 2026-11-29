"""Run control for registered A/B windows and read-only accounting of finished windows."""
from __future__ import annotations

from collections import Counter
import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid

from perf_evidence import MIN_FREE_BYTES, digest, read_records
from perf_host import HOST_MAX_GAP_SECONDS, other_heavy_runs
from perf_v192_resource_control import (
    BOOTSTRAPS, SEED, classify, combined, diagnose, digest_value, history, noise_stop, summarize,
)


def host_snapshot(out):
    commands = {"data_volume": ["df", "-k", "/System/Volumes/Data"], "vm_volume": ["df", "-k", "/System/Volumes/VM"],
                "swap": ["sysctl", "vm.swapusage"], "vm_stat": ["vm_stat"],
                "cpu_processes": ["ps", "-Ao", "pid=,ppid=,pcpu=,comm="]}
    raw, errors = {}, []
    for key, command in commands.items():
        try:
            raw[key] = subprocess.check_output(command, text=True, timeout=5, stderr=subprocess.STDOUT)
        except (OSError, subprocess.SubprocessError) as error:
            errors.append(f"{key}: {error}; {getattr(error, 'output', '')}")
    if errors:
        return {**raw, "errors": errors}
    try:
        return {**raw, **host_values(out, raw), "other_heavy_runs": other_heavy_runs()}
    except (OSError, TypeError, IndexError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        return {**raw, "errors": [f"{type(error).__name__}: {error}"]}


def swap_used_bytes(text):
    swap = re.search(r"\bused\s*=\s*([\d.]+)([BKMG])\b", text)
    if not swap:
        raise ValueError("unrecognized_sysctl_swapusage")
    return int(float(swap[1]) * 1024 ** "BKMG".index(swap[2]))


def host_values(out, raw):
    page_size = int(re.search(r"page size of (\d+) bytes", raw["vm_stat"])[1])
    def pages(name):
        return page_size * int(re.search(rf"^{name}:\s+(\d+)\.", raw["vm_stat"], re.M)[1])
    free = [shutil.disk_usage(out).free, *[int(raw[k].splitlines()[-1].split()[3]) * 1024
                                          for k in ("data_volume", "vm_volume")]]
    processes, observed_self = [], False
    for line in raw["cpu_processes"].splitlines():
        pid, parent, pct, command = line.strip().split(None, 3)
        observed_self |= int(pid) == os.getpid()
        if int(pid) in (os.getpid(), os.getppid()) or (int(parent) == os.getpid() and Path(command).name == "ps"):
            continue
        cpu = float(pct)
        if not math.isfinite(cpu) or cpu < 0:
            raise ValueError("invalid_cpu_percentage")
        processes.append({"pid": int(pid), "cpu_percent": cpu, "command": command})
    if not observed_self or not processes:
        raise ValueError("incomplete_cpu_process_snapshot")
    busiest = max(processes, key=lambda row: row["cpu_percent"])
    return {"free_bytes": min(free), "swap_used_bytes": swap_used_bytes(raw["swap"]),
            "free_memory_bytes": pages("Pages free"), "compressor_bytes": pages("Pages occupied by compressor"),
            "highest_cpu_process": busiest, "max_external_cpu_percent": busiest["cpu_percent"]}


def label_sequence(mode, calibrations, pair_count):
    if mode == "default":
        labels = [f"A0_{i:02d}" for i in range(1, calibrations + 1)]
        for i in range(1, pair_count + 1):
            labels.extend(f"{lane}{i}" for lane in ("AB" if i % 2 else "BA"))
    else:
        labels = [f"calibration-{i}" for i in range(calibrations)]
        for i in range(pair_count):
            lanes = ("fast", "reference") if i % 2 == 0 else ("reference", "fast")
            labels.extend(f"pair-{i}-{lane}" for lane in lanes)
    return labels


def compact(row, *, delivery=False):
    scope = row.get("requested_delivery", {}) if delivery else row
    result = {k: scope.get(k) for k in ("seconds", "rss_bytes", "run_bytes", "footprint_bytes")}
    versions = row.get("engine_versions", {})
    if (row.get("timing_instrumentation") == "tracemalloc" and versions.get("numerical_engine_version", "v1") == "v1"
            and row.get("engine_used") in {"statsmodels", "linearmodels", "lifelines", "workbench"}):
        result["allocation_peak_bytes"] = scope.get("tracemalloc_peak_bytes")
    writes = scope.get("write_counters", {})
    if writes.get("source") == "darwin.proc_pid_rusage.v4" and writes.get("scope") == "worker_process_all_threads":
        from perf_footprint import write_delta
        if write_delta(writes["before"], writes["after"]) == writes:
            result["worker_logical_write_bytes"] = writes["logical_bytes"]
            result["worker_diskio_bytes"] = writes["diskio_bytes"]
    # No current v2 request-wide allocator or verified complete write stream exists in legacy journals.
    # Observing the final files or worker-only block I/O does not measure overwritten/child bytes.
    return result


def ordered_rows(rows, mode, registered, revisions, *, traced, delivery=False):
    labels = [r.get("label", "") for r in rows]
    prefix = "A0_" if mode == "default" else "calibration-"
    n = sum(label.startswith(prefix) for label in labels)
    remaining = len(rows) - n
    want = label_sequence(mode, n, (remaining + 1) // 2)
    errors = []
    if labels != want[:len(labels)] or (remaining and n < 5):
        errors.append("alternating_order")
    if remaining % 2:
        errors.append("incomplete_pair")
    for row, label in zip(rows, labels, strict=True):
        baseline = label.startswith("A") if mode == "default" else label.startswith(prefix) or label.endswith("-reference")
        lane = "baseline" if baseline else "candidate"
        expected = {"version_commit": revisions[lane], "input_sha256": registered["input_sha256"],
                    "actual_engine": registered[f"{lane}_engine"], "status": "completed", "returncode": 0,
                    "timing_instrumentation": "tracemalloc" if traced else "none",
                    "default_product_path": mode == "default" or baseline}
        for key, required in expected.items():
            if row.get("engine_used" if key == "actual_engine" else key) != required:
                errors.append(f"{label}.{key}")
        if row.get("host_monitor", {}).get("valid") is not True:
            errors.append(f"{label}.host_invalid")
    pairs = []
    for i in range(n, len(rows) - 1, 2):
        x, y = rows[i:i + 2]
        baseline_first = labels[i].startswith("A") if mode == "default" else labels[i].endswith("-reference")
        a, b = (x, y) if baseline_first else (y, x)
        pairs.append((compact(a, delivery=delivery), compact(b, delivery=delivery)))
    return [compact(r, delivery=delivery) for r in rows[:n]], pairs, errors


class WindowStop(RuntimeError):
    pass


class Window:
    def __init__(self, registration, out, mode, cases, traced):
        self.out, self.mode, self.traced = out, mode, traced
        self.reg = json.loads(registration.read_text())
        if self.reg["comparison"] != mode or set(self.reg["cases"]) != set(cases) or len(cases) != len(set(cases)):
            raise ValueError("registered comparison and case selection must match")
        for key in ("reserve_bytes", "min_free_memory_bytes", "max_swap_used_bytes", "max_compressor_bytes"):
            value = self.reg["host"][key]
            if type(value) is not int or value < 0 or (key == "reserve_bytes" and not value):
                raise ValueError(f"invalid registered host bound: {key}")
        cpu_limit = self.reg["host"]["external_cpu_limit_percent"]
        if type(cpu_limit) not in (float, int) or not math.isfinite(cpu_limit) or not 0 < cpu_limit <= 100:
            raise ValueError("invalid registered external CPU limit")
        for profile in self.reg["cases"].values():
            if not re.fullmatch("[a-f0-9]{64}", profile["input_sha256"]) or not all(
                    profile.get(f"{lane}_engine") for lane in ("baseline", "candidate")):
                raise ValueError("registered fixed input and actual engines required")
        if any(not re.fullmatch("[a-f0-9]{40}", self.reg["revisions"][lane]) for lane in ("baseline", "candidate")):
            raise ValueError("registered full commit SHAs required")
        self.ledger = out / ("measurements.jsonl" if mode == "default" else "journal.jsonl")
        self.details = {"schema_version": 1, "registration": self.reg, "registration_sha256": digest(registration),
                        "comparison": mode, "traced": traced, "planned_cases": cases, "cases": {}, "probes": [],
                        "window_id": uuid.uuid4().hex, "started_ns": time.time_ns(), "bootstrap_draws": BOOTSTRAPS,
                        "bootstrap_seed": SEED, "journal": self.ledger.name}
        self.report = out / "resource-window.json"
        if self.report.exists() or self.ledger.exists() or (out / "active").exists():
            raise FileExistsError("preserve previous window and use a fresh output root")
        out.mkdir(parents=True, exist_ok=True)
        with self.report.open("x") as stream:
            json.dump(self.details, stream)

    def save(self):
        tmp = self.report.with_suffix(".tmp")
        with tmp.open("w") as stream:
            json.dump(self.details, stream, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, self.report)

    def bind(self, revisions, builds):
        if self.reg["revisions"] != revisions or not builds:
            raise WindowStop("revision_or_build_identity_mismatch")
        self.details["build_and_source_sha256"] = digest_value(builds)

    def input(self, case, sha):
        if self.reg["cases"][case]["input_sha256"] != sha:
            raise WindowStop(f"{case}.input_sha256_mismatch")

    def before(self, case, label):
        if label != "window-preflight" and not self.details.get("build_and_source_sha256"):
            raise WindowStop("missing_build_and_source_binding")
        limits = self.reg["host"]
        values = host_snapshot(self.out)
        failed = ["incomplete_host_preflight"] if values.get("errors") else [name for name, invalid in (
            ("disk_reserve", values["free_bytes"] <= MIN_FREE_BYTES + limits["reserve_bytes"]),
            ("free_memory", values["free_memory_bytes"] < limits["min_free_memory_bytes"]),
            ("compressor", values["compressor_bytes"] > limits["max_compressor_bytes"]),
            ("swap", values["swap_used_bytes"] > limits["max_swap_used_bytes"]),
            ("external_cpu", values["max_external_cpu_percent"] >= limits["external_cpu_limit_percent"]),
            ("host_busy", bool(values["other_heavy_runs"]))) if invalid]
        self.details["probes"].append({"case": case, "label": label, "values": values, "failed": failed})
        self.save()
        if failed:
            raise WindowStop(f"{case}.{label}." + ",".join(failed))

    def observed(self, case, row):
        label = row["label"]
        baseline = (label.startswith("A") if self.mode == "default"
                    else label.startswith("calibration-") or label.endswith("-reference"))
        engine = self.reg["cases"][case]["baseline_engine" if baseline else "candidate_engine"]
        if row.get("engine_used") != engine or row.get("status") != "completed" or row.get("returncode") != 0:
            raise WindowStop(f"{case}.{label}.actual_engine_or_worker_status")
        if row.get("input_sha256") != self.reg["cases"][case]["input_sha256"]:
            raise WindowStop(f"{case}.{label}.input_sha256_mismatch")
        from perf_fast_engine import verify_host_trace
        if self.mode == "optional-iv":
            identity = row.get("source_identity_before")
            if (not identity or row.get("source_identity_after") != identity or
                    digest_value(identity) != self.details["build_and_source_sha256"]):
                raise WindowStop(f"{case}.{label}.source_or_build_changed")
            if not baseline and row.get("runtime_engine_selection", {}).get("build") != identity.get("native_build"):
                raise WindowStop(f"{case}.{label}.runtime_build_mismatch")
        monitor = row["host_monitor"]
        name = f"{case}-{label}" if self.mode == "default" else label
        verify_host_trace(monitor, (self.out / "host" / f"{name}.jsonl").resolve())
        if (monitor.get("valid") is not True or monitor["covers_worker"] is not True
                or monitor["overlap"] or monitor["errors"] or monitor["max_gap_seconds"] > HOST_MAX_GAP_SECONDS):
            raise WindowStop(f"{case}.{label}.host_invalid")

    def calibrated(self, case, calibration):
        reasons = noise_stop([compact(row) for row in calibration], traced=self.traced)
        reasons.extend("delivery." + why for why in noise_stop(
            [compact(row, delivery=True) for row in calibration], traced=self.traced))
        if reasons:
            self.case_result(case)
            raise WindowStop(f"{case}: " + ", ".join(reasons))

    def case_result(self, case, errors=()):
        runs = [r["metadata"] for r in read_records(self.ledger) if r["metadata"]["case"] == case]
        def decision(delivery):
            calibration, pairs, invalid = ordered_rows(runs, self.mode, self.reg["cases"][case],
                                                       self.reg["revisions"], traced=self.traced, delivery=delivery)
            return classify(calibration, pairs, traced=self.traced, evidence_errors=[*invalid, *errors])
        result, delivery = decision(False), decision(True)
        result["journal_rows"] = len(runs)
        result["analysis_status"] = result["status"]
        result["requested_delivery"] = delivery
        result["status"] = combined([result["status"], delivery["status"]])
        result["stop_window"] |= delivery["stop_window"]
        if delivery["status"] != "pass":
            result["reasons"].extend("delivery." + why for why in delivery["reasons"])
            if result["analysis_status"] == "pass" and delivery["diagnosis"]["stages"]:
                result["diagnosis"] = diagnose(["delivery.run_bytes_or_report_materialization"])
        result["development_comparison"] = ("default_vs_v1.9.0" if self.mode == "default"
                                           else "same_commit_optional_vs_reference")
        self.details["cases"][case] = result
        self.save()
        return result

    def complete_case(self, case, errors=()):
        result = self.case_result(case, errors)
        if result["stop_window"]:
            raise WindowStop(f"{case}: " + ", ".join(result["reasons"]))

    def finish(self, reason=None, *, invalid=False):
        self.details["invalid_evidence"] = invalid
        if reason:
            self.details["stop_reason"] = reason
        if self.ledger.is_file():
            # Recover any journaled failures/partial pairs even if the original driver exited early.
            try:
                counts = Counter(r["metadata"]["case"] for r in read_records(self.ledger))
                for case, count in counts.items():
                    previous = self.details["cases"].get(case, {})
                    if previous.get("journal_rows") != count:
                        self.case_result(case, [reason or "driver_stopped_before_case_decision"])
            except (OSError, ValueError, TypeError, KeyError) as error:
                self.details.update(invalid_evidence=True, journal_error=f"{type(error).__name__}: {error}")
        identity = {key: self.details.get(key) for key in ("schema_version", "registration", "build_and_source_sha256",
                    "traced", "planned_counts", "bootstrap_draws", "bootstrap_seed")}
        self.details["series_sha256"] = digest_value(identity)
        self.details["journal_sha256"] = digest(self.ledger) if self.ledger.exists() else None
        self.details["evidence_sha256"] = self.details["journal_sha256"] or digest_value(self.details["window_id"])
        self.details["summary"] = summarize(self.details)
        self.details["finished_ns"] = time.time_ns()
        self.details["decision_sha256"] = digest_value(self.details)
        self.save()
        return 0 if self.details["summary"]["status"] == "pass" else 1


def registered_run(registration, out, mode, cases, traced, run):
    if registration is None:
        return run(None)
    window = Window(registration, out, mode, cases, traced)
    try:
        window.before("*", "window-preflight")
        code = run(window)
    except WindowStop as error:
        return window.finish(str(error))
    except (OSError, ValueError, AttributeError, IndexError, TypeError, KeyError, RuntimeError,
            subprocess.SubprocessError, SystemExit) as error:
        return window.finish(f"{type(error).__name__}: {error}", invalid=True)
    return window.finish("product_or_evidence_guard_failed" if code else None, invalid=bool(code))


def historical_replay(journal, expected_sha, case, mode, baseline_sha, candidate_sha, input_sha, engines):
    if digest(journal) != expected_sha:
        raise ValueError("historical journal SHA-256 mismatch")
    records = [r["metadata"] for r in read_records(journal) if r["metadata"]["case"] == case]
    if not records:
        raise ValueError("no measurements for that case")
    reg = dict(input_sha256=input_sha, baseline_engine=engines[0], candidate_engine=engines[1])
    revisions = dict(baseline=baseline_sha, candidate=candidate_sha)
    traced = {r.get("timing_instrumentation") for r in records}
    if len(traced) != 1 or traced.pop() != "none":
        raise ValueError("historical uninstrumented comparison required")
    cal, pairs, gaps = ordered_rows(records, mode, reg, revisions, traced=False)
    # Keep raw mathematical results separately from the eligibility of old evidence.
    missing_engine = {f"{r['label']}.actual_engine" for r in records if r.get("engine_used") is None}
    fatal = [error for error in gaps if error not in missing_engine]
    return {"case": case, "comparison": mode, "journal_sha256": expected_sha, "rows": len(records),
            "revisions": revisions, "input_sha256": input_sha, "row_identity_gaps": gaps,
            "scope": "historical descriptive replay; current registered host limits were not observed",
            "analysis": classify(cal, pairs, evidence_errors=fatal)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    tally = commands.add_parser("history", help="Verify retained journal hashes and count comparable full retests.")
    tally.add_argument("reports", type=Path, nargs="+")
    replay = commands.add_parser("replay", help="Reclassify unchanged historical product journals offline.")
    replay.add_argument("--journal", type=Path, required=True)
    replay.add_argument("--sha256", required=True)
    replay.add_argument("--case", required=True)
    replay.add_argument("--comparison", choices=["default", "optional-iv"], required=True)
    replay.add_argument("--baseline", required=True)
    replay.add_argument("--candidate", required=True)
    replay.add_argument("--input-sha256", required=True)
    replay.add_argument("--engines", required=True, nargs=2)
    args = parser.parse_args()
    if args.command == "replay":
        print(json.dumps(historical_replay(args.journal, args.sha256, args.case, args.comparison,
                                           args.baseline, args.candidate, args.input_sha256, args.engines), indent=2))
        return
    windows = []
    for path in args.reports:
        report = json.loads(path.read_text())
        journal = path.parent / report["journal"]
        actual = digest(journal) if journal.is_file() else None
        if (digest_value({k: v for k, v in report.items() if k != "decision_sha256"}) != report.get("decision_sha256")
                or not report.get("finished_ns") or report["journal_sha256"] != actual
                or report["evidence_sha256"] != (actual or digest_value(report["window_id"]))):
            parser.error(f"{path}: incomplete or raw journal identity changed")
        read_records(journal)
        windows.append(report)
    print(json.dumps(history(sorted(windows, key=lambda r: r["started_ns"])), indent=2))


if __name__ == "__main__":
    main()
