"""Exercise resource decisions with recorded rows, without a workload or a host probe."""
from copy import deepcopy
import json
import hashlib
import os
import sys

import pytest

from perf_v192_resource_control import (
    classify, history, noise_stop, paired_interval, summarize,
)


def row(seconds=10, rss=100, size=200, footprint=80):
    return {"seconds": seconds, "rss_bytes": rss, "run_bytes": size, "footprint_bytes": footprint}


def pairs(a, b):
    return [(row(x), row(y)) for x, y in zip(a, b, strict=True)]


def test_paired_bootstrap_resamples_intact_ratios_without_calibration():
    observations = pairs([1, 2, 3, 4, 5], [2, 4, 6, 8, 10])
    result = paired_interval([b["seconds"] / a["seconds"] for a, b in observations])
    assert result["ci95"] == [2, 2] and result["median_paired_ratio"] == 2
    assert result["status"] == "regression" and result["pairs"] == 5
    assert paired_interval([1.05] * 5)["status"] == "pass"
    assert paired_interval([1, 1, 1, 1.1, 1.1])["status"] == "undecided"
    high_calibration = [row(99) for _ in range(5)]
    decision = classify(high_calibration, observations)
    assert decision["release"]["seconds"] == result
    assert decision["development"]["status"] == "undecided"


def test_noise_stops_before_pair_one_and_exact_five_percent_is_outside():
    # Sample SD = 5, median = 100.
    rows = [row(rss=x) for x in [95, 95, 100, 105, 105]]
    assert not noise_stop(rows[:4])
    assert noise_stop(rows) == ["calibration.rss_bytes.noise_at_or_above_0.05"]
    decision = classify(rows, [])
    assert decision["status"] == "undecided" and decision["stop_window"]
    assert not decision["full"] and decision["release"]["rss_bytes"]["pairs"] == 0
    assert decision["diagnosis"]["stages"] == ["fit", "diagnostics"]


def test_traced_time_and_unobserved_bytes_never_pass_by_substitution():
    runs = [row() for _ in range(5)]
    decision = classify(runs, list(zip(runs, runs)), traced=True)
    assert decision["release"]["seconds"]["status"] == "undecided"
    assert decision["development"]["status"] == "undecided"
    assert decision["deterministic"]["allocation_peak_bytes"]["status"] == "undecided"
    assert decision["deterministic"]["written_bytes"]["status"] == "undecided"
    assert decision["footprint_monitor"]["status"] == "pass"


def test_footprint_noise_does_not_stop_a_window_and_directory_regression_targets_writers():
    calibration = [row(footprint=x) for x in [10, 90, 15, 20, 25]]
    assert not noise_stop(calibration)
    observations = [(row(size=200), row(size=212)) for _ in range(5)]
    decision = classify(calibration, observations)
    assert decision["development"]["status"] == decision["status"] == "regression"
    assert decision["stop_window"]
    assert decision["diagnosis"]["stages"] == ["report"]
    assert decision["release"]["run_bytes"]["ci95"] == [1.06, 1.06]


def test_monitor_only_or_deterministic_signals_never_replace_invalid_observations():
    runs = [row() for _ in range(5)]
    decision = classify(runs, list(zip(runs, runs)), evidence_errors=["actual_engine_changed"])
    assert decision["status"] == "undecided" and decision["stop_window"]
    assert decision["release"]["seconds"]["status"] == "undecided"
    assert "actual_engine_changed" in decision["reasons"]
    assert not decision["full"]
    assert "calibration.rss_bytes.invalid_or_missing" in noise_stop([row(rss=float("nan"))] * 5)


def test_distinct_complete_retests_only_count_once_and_keep_the_denominator():
    runs = [row() for _ in range(5)]
    good = classify(runs, list(zip(runs, runs)))
    noisy = classify([row(rss=x) for x in (50, 90, 100, 105, 110)], list(zip(runs, runs)))
    early = classify([row(rss=x) for x in (50, 90, 100, 105, 110)], [])
    def window(d, key, group="1" * 64):
        return {"series_sha256": group, "evidence_sha256": key * 64,
                "cases": {"panel": d}, "planned_cases": ["panel"]}
    first, partial, second, third = [window(d, key) for d, key in zip(
        (good, early, noisy, good), "1234", strict=True)]
    other = window(noisy, "5", "a" * 64)
    result = history([first, partial, second, deepcopy(second), third, other])
    group = result["series"]["1" * 64]
    assert (group["rounds"], group["complete_rounds"], group["full_retests"],
            group["undecided_full_retests"], group["undecided_rounds"]) == (4, 3, 2, 1, 2)
    assert result["series"]["a" * 64]["full_retests"] == 0
    different = {**second, "cases": {"panel": good}}
    with pytest.raises(ValueError, match="conflicting"):
        history([second, different])
    assert not summarize({**first, "planned_cases": ["panel", "iv"]})["full"]


def registration():
    return {"comparison": "default", "revisions": {"baseline": "a" * 40, "candidate": "b" * 40},
            "cases": {"panel": {"input_sha256": "c" * 64, "baseline_engine": "linearmodels",
                                "candidate_engine": "linearmodels"}},
            "host": {"reserve_bytes": 500_000_000, "min_free_memory_bytes": 10, "external_cpu_limit_percent": 30,
                     "max_compressor_bytes": 20, "max_swap_used_bytes": 30}}


def test_preflight_preserves_rejection_and_launches_no_worker(tmp_path, monkeypatch):
    from perf_v192_resource_window import registered_run
    import perf_v192_resource_window as module
    config = tmp_path / "registered.json"
    config.write_text(json.dumps(registration()))
    probe = {"free_bytes": 5_499_999_999, "free_memory_bytes": 11, "compressor_bytes": 22,
             "swap_used_bytes": 31, "max_external_cpu_percent": 30., "other_heavy_runs": ["example pytest"]}
    monkeypatch.setattr(module, "host_snapshot", lambda path: probe)
    launched = []
    def run(window):
        window.bind(registration()["revisions"], {"hash": "build"})
        window.input("panel", "c" * 64)
        window.before("panel", "A0_01")
        launched.append(True)
        return 0
    out = tmp_path / "round"
    assert registered_run(config, out, "default", ["panel"], False, run) != 0
    report = json.loads((out / "resource-window.json").read_text())
    assert not launched and report["summary"] == {"status": "undecided", "full": False}
    for reason in ("disk_reserve", "compressor", "swap", "host_busy", "external_cpu"):
        assert reason in report["stop_reason"]
    assert report["probes"][0]["values"] == probe


def test_missing_or_swapped_pair_order_and_mixed_engines_reject_the_journal():
    from perf_v192_resource_window import ordered_rows
    reg = registration()["cases"]["panel"]
    def observed(label):
        return dict(row(), label=label, input_sha256="c" * 64, engine_used="linearmodels",
                    version_commit="a" * 40 if label.startswith("A") else "b" * 40,
                    default_product_path=True, timing_instrumentation="none", status="completed",
                    returncode=0, host_monitor={"valid": True})
    labels = [f"A0_{i:02d}" for i in range(1, 6)]
    labels += ["A1", "B1", "B2", "A2", "A3", "B3", "B4", "A4", "A5", "B5"]
    rows = [observed(label) for label in labels]
    def read(values):
        return ordered_rows(values, "default", reg, registration()["revisions"], traced=False)
    cal, ab, errors = read(rows)
    assert (len(cal), len(ab), errors) == (5, 5, [])
    wrong = deepcopy(rows)
    wrong[5], wrong[6] = wrong[6], wrong[5]
    assert "alternating_order" in read(wrong)[2]
    wrong = deepcopy(rows)
    wrong[-1]["engine_used"] = "arboris-engine"
    assert any("actual_engine" in x for x in read(wrong)[2])
    wrong = deepcopy(rows)
    wrong[-1]["input_sha256"] = "f" * 64
    assert any("input_sha256" in x for x in read(wrong)[2])
    assert "incomplete_pair" in read(rows[:-1])[2]


def test_counter_scope_keeps_logical_physical_and_final_directory_bytes_separate():
    from perf_footprint import write_delta
    from perf_v192_resource_window import compact
    start = {"logical_writes": 8192, "diskio_byteswritten": 4096, "child_elapsed_abstime": 0}
    end = {"logical_writes": 28672, "diskio_byteswritten": 12288, "child_elapsed_abstime": 0}
    receipt = write_delta(start, end)
    assert receipt["logical_bytes"] == 20480 and receipt["diskio_bytes"] == 8192
    assert receipt["scope"] == "worker_process_all_threads"
    saved = dict(row(), write_counters=receipt, timing_instrumentation="tracemalloc",
                 tracemalloc_peak_bytes=203, engine_used="linearmodels")
    assert compact(saved)["worker_logical_write_bytes"] == 20480
    assert compact(saved)["allocation_peak_bytes"] == 203
    assert compact(saved).get("written_bytes") is None
    assert write_delta(start, dict(end, child_elapsed_abstime=5))["waited_children_observed"] is True
    assert write_delta({}, {})["logical_bytes"] is None
    assert write_delta(start, dict(end, logical_writes=1))["logical_bytes"] is None


def test_readable_host_snapshot_checks_both_volumes_and_uses_bytes(tmp_path, monkeypatch):
    import perf_v192_resource_window as module
    samples = {"df": "Filesystem 1024-blocks Used Available Capacity iused ifree %iused Mounted on\n"
                     "/dev/disk 10000000 4000000 6000000 40% 2 1 0% /System/Volumes/Data\n",
               "sysctl": "vm.swapusage: total = 8000.00M  used = 2.50M  free = 3.50M  (encrypted)\n",
               "ps": f"{os.getpid()} 1 95.0 python\n90101 {os.getpid()} 60.0 /bin/ps\n90097 1 31.0 unrelated\n",
               "vm_stat": 'Mach Virtual Memory Statistics: (page size of 16384 bytes)\n'
                          'Pages free:                             10.\nPages occupied by compressor: 20.\n'}
    monkeypatch.setattr(module.subprocess, "check_output", lambda cmd, **kw: samples[cmd[0]])
    monkeypatch.setattr(module, "other_heavy_runs", lambda: [])
    probe = module.host_snapshot(tmp_path)
    assert probe["free_memory_bytes"] == 163840 and probe["compressor_bytes"] == 327680
    assert probe["swap_used_bytes"] == 2621440 and probe["free_bytes"] <= 6000000 * 1024
    assert probe["max_external_cpu_percent"] == 31. and probe["highest_cpu_process"]["command"] == "unrelated"
    assert "data_volume" in probe and "vm_volume" in probe


def test_optional_driver_stops_before_first_candidate_and_keeps_all_five_records(tmp_path, monkeypatch):
    import perf_fast_engine as driver
    import perf_v192_resource_window as window
    from perf_evidence import append_record, read_records
    cfg = registration()
    cfg.update(comparison="optional-iv", revisions=dict.fromkeys(("baseline", "candidate"), "a" * 40))
    cfg["cases"] = {"iv": {**cfg["cases"]["panel"], "candidate_engine": "arboris-engine"}}
    reg = tmp_path / "registration.json"
    reg.write_text(json.dumps(cfg))
    out = tmp_path / "round"
    monkeypatch.setattr(sys, "argv", ["perf_fast_engine", "--out", str(out), "--v192-window", str(reg)])
    monkeypatch.setattr(window, "host_snapshot", lambda _: {"free_bytes": 10**12, "free_memory_bytes": 20,
                        "compressor_bytes": 10, "swap_used_bytes": 10, "max_external_cpu_percent": 1., "other_heavy_runs": []})
    monkeypatch.setattr(driver, "pin_input_manifest", lambda *_: ({"sha256": "c" * 64}, "d" * 64, "d" * 64))
    monkeypatch.setattr(driver.subprocess, "check_output", lambda cmd, **kw: "a" * 40 if "rev-parse" in cmd else "")
    identity = {"sources": {"fixture": "f" * 64}, "native_build": {"build_identity_sha256": "b" * 64}}
    monkeypatch.setattr(driver, "measurement_identity", lambda: identity)
    calls = []
    def recorded(root, manifest, engine, label, ledger, commit, *, inherit_environment):
        assert engine == "reference" and inherit_environment
        assert len(calls) < 5
        metrics = row(rss=[95, 95, 100, 105, 105][len(calls)])
        calls.append(label)
        trace = root / "host" / f"{label}.jsonl"
        trace.parent.mkdir(exist_ok=True)
        trace.write_text("".join(json.dumps({"monotonic_seconds": t, "other_heavy_runs": []}) + "\n" for t in (1., 1.1)))
        monitor = {"evidence": str(trace), "sha256": hashlib.sha256(trace.read_bytes()).hexdigest(), "samples": 2,
                   "max_gap_seconds": 1.1 - 1., "worker_started_monotonic": 1., "worker_ended_monotonic": 1.1,
                   "overlap": [], "errors": [], "covers_worker": True, "valid": True, "raw_evidence_verified": True}
        saved = dict(metrics, case="iv", label=label, default_product_path=True, engine_used="linearmodels",
                     input_sha256="c" * 64, version_commit=commit, status="completed", returncode=0,
                     requested_delivery=metrics, source_identity_before=identity, source_identity_after=identity,
                     timing_instrumentation="none", host_monitor=monitor)
        append_record(ledger, {"record_id": label, "file_count": 0, "files": [], "metadata": saved})
        return saved
    monkeypatch.setattr(driver, "observe", recorded)
    assert driver.main() == 1
    assert len(read_records(out / "journal.jsonl")) == len(calls) == 5
    report = json.loads((out / "resource-window.json").read_text())
    assert report["summary"] == {"status": "undecided", "full": False}
    assert report["cases"]["iv"]["complete_pairs"] == 0
    assert "calibration.rss_bytes.noise_at_or_above_0.05" in report["stop_reason"]
    assert "measurement_aborted" in json.loads((out / "report.json").read_text())["summary"]["failures"][0]
    monkeypatch.setattr(sys, "argv", ["window", "history", str(out / "resource-window.json")])
    window.main()
    old = (out / "journal.jsonl").read_text()
    (out / "journal.jsonl").write_text(old + "\n")
    with pytest.raises(SystemExit):
        window.main()


def test_default_driver_checks_window_before_entering_measurement(tmp_path, monkeypatch):
    import perf_1m as driver
    import perf_v192_resource_window as window
    reg, out = tmp_path / "reg.json", tmp_path / "round"
    reg.write_text(json.dumps(registration()))
    monkeypatch.setattr(window, "host_snapshot", lambda _: {"errors": ["sysctl unavailable"]})
    monkeypatch.setattr(driver, "run_ab", lambda *_: pytest.fail("no calibration on failed preflight"))
    assert driver.ab_main(["--out", str(out), "--baseline-repo", str(tmp_path), "--cases", "panel",
                           "--v192-window", str(reg)]) == 1
    report = json.loads((out / "resource-window.json").read_text())
    assert report["probes"][0]["values"]["errors"] == ["sysctl unavailable"]
    assert report["journal_sha256"] is None and report["summary"]["status"] == "undecided"


@pytest.mark.parametrize(("delivery_growth", "verdict"), [(1., "pass"), (1.06, "regression")])
def test_complete_journal_checks_requested_delivery_and_preserves_the_origin(tmp_path, monkeypatch,
                                                                            delivery_growth, verdict):
    import perf_v192_resource_window as window
    from perf_evidence import append_record, digest
    reg, out = tmp_path / "reg.json", tmp_path / "round"
    cfg = registration()
    reg.write_text(json.dumps(cfg))
    monkeypatch.setattr(window, "host_snapshot", lambda _: {"free_bytes": 10**12, "free_memory_bytes": 20,
                        "compressor_bytes": 10, "swap_used_bytes": 10, "max_external_cpu_percent": 1., "other_heavy_runs": []})
    def run(controller):
        controller.bind(cfg["revisions"], {"source": "synthetic"})
        controller.input("panel", cfg["cases"]["panel"]["input_sha256"])
        for label in window.label_sequence("default", 5, 5):
            baseline = label.startswith("A")
            observation = dict(row(), case="panel", label=label, status="completed", returncode=0,
                               default_product_path=True, engine_used="linearmodels", timing_instrumentation="none",
                               version_commit=cfg["revisions"]["baseline" if baseline else "candidate"],
                               input_sha256=cfg["cases"]["panel"]["input_sha256"], host_monitor={"valid": True},
                               requested_delivery=row(size=200 if baseline else int(200 * delivery_growth)))
            append_record(controller.ledger, {"record_id": label, "file_count": 0, "files": [], "metadata": observation})
        controller.complete_case("panel")
        return 0
    assert window.registered_run(reg, out, "default", ["panel"], False, run) == int(verdict != "pass")
    result = json.loads((out / "resource-window.json").read_text())
    assert result["summary"] == {"status": verdict, "full": True}
    case = result["cases"]["panel"]
    assert case["analysis_status"] == "pass" and case["requested_delivery"]["status"] == verdict
    if verdict == "regression":
        assert case["diagnosis"]["stages"] == ["report"]
    journal = out / "measurements.jsonl"
    source_sha = digest(journal)
    history = window.historical_replay(journal, source_sha, "panel", "default", *cfg["revisions"].values(),
                                      cfg["cases"]["panel"]["input_sha256"], ["linearmodels", "linearmodels"])
    assert history["rows"] == 15 and not history["row_identity_gaps"] and source_sha == digest(journal)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        window.historical_replay(journal, "0" * 64, "panel", "default", *cfg["revisions"].values(),
                                 cfg["cases"]["panel"]["input_sha256"], ["linearmodels", "linearmodels"])
