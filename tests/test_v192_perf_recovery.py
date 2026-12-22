"""An inconclusive group probe must keep the real gate lock until ESRCH.

A stopped optional-IV window must classify all journaled observations.

Exercise the campaign lifecycle using receipt fixtures, without fitting or observing a host."""
import errno
import os
from pathlib import Path
import signal
import subprocess
import sys
import pytest
import gate_lock
import json
from perf_evidence import append_record, read_records
from perf_v192_resource_window import Window, label_sequence
from contextlib import nullcontext
import hashlib
from types import SimpleNamespace
import perf_v192_poisson_hc0 as bench


@pytest.mark.parametrize("denials", [1, 3])
def test_group_probe_permission_denied_keeps_lock_until_group_disappears(tmp_path, monkeypatch, denials):
    lock = tmp_path / "lock"
    contender = [
        sys.executable, "-c",
        "import runpy, sys; run_locked = runpy.run_path(sys.argv[1])['run_locked']; "
        "sys.exit(run_locked([sys.executable, '-c', 'print(42)'], lock_path=sys.argv[2]))",
        str(Path(gate_lock.__file__).resolve()), str(lock),
    ]
    probes = []
    real_killpg = os.killpg

    def probe(group, signum):
        if signum != 0:
            return real_killpg(group, signum)
        probes.append(group)
        assert len(probes) <= denials + 1
        attempt = subprocess.run(contender, capture_output=True, text=True, timeout=5)
        assert attempt.returncode == 3 and not attempt.stdout
        assert "REFUSING" in attempt.stderr
        if len(probes) <= denials:
            raise PermissionError(errno.EPERM, "group state unavailable")
        raise ProcessLookupError(errno.ESRCH, "group no longer exists")

    monkeypatch.setattr(os, "killpg", probe)
    body = "import os, signal, time; os.kill(os.getppid(), signal.SIGTERM); time.sleep(5)"
    assert gate_lock.run_locked([sys.executable, "-c", body], lock_path=lock) == 128 + signal.SIGTERM
    assert len(probes) == denials + 1 and len(set(probes)) == 1
    next_run = subprocess.run(contender, capture_output=True, text=True, timeout=5)
    assert next_run.returncode == 0 and next_run.stdout.strip() == "42"


def test_sixth_pair_interruption_invalidates_cached_five_pair_pass(tmp_path):
    revision = "a" * 40
    profile = {"input_sha256": "c" * 64, "baseline_engine": "linearmodels", "candidate_engine": "arboris-engine"}
    registration = tmp_path / "registration.json"
    registration.write_text(json.dumps({
        "comparison": "optional-iv", "cases": {"iv": profile},
        "revisions": {"baseline": revision, "candidate": revision},
        "host": {"reserve_bytes": 1, "min_free_memory_bytes": 0, "max_swap_used_bytes": 0,
                 "max_compressor_bytes": 0, "external_cpu_limit_percent": 50},
    }))
    window = Window(registration, tmp_path / "round", "optional-iv", ["iv"], False)
    window.details["planned_counts"] = {"calibrations": 5, "pairs": 6}
    metrics = dict(seconds=10, rss_bytes=100, run_bytes=200, footprint_bytes=80)
    for index, label in enumerate(label_sequence("optional-iv", 5, 6)[:-1], start=1):
        reference = not label.endswith("-fast")
        row = dict(metrics, case="iv", label=label, default_product_path=reference,
                   engine_used=profile["baseline_engine" if reference else "candidate_engine"],
                   version_commit=revision, input_sha256=profile["input_sha256"], status="completed",
                   returncode=0, timing_instrumentation="none", host_monitor={"valid": True},
                   requested_delivery=metrics)
        append_record(window.ledger, {"record_id": label, "file_count": 0, "files": [], "metadata": row})
        if index == 15:
            window.complete_case("iv")
            assert window.details["cases"]["iv"]["status"] == "pass"

    assert window.finish("iv.pair-5-fast.host_busy") == 1
    decision = json.loads(window.report.read_text())
    assert len(read_records(window.ledger)) == 16
    assert decision["summary"] == {"status": "undecided", "full": False}
    case = decision["cases"]["iv"]
    assert case["status"] == "undecided" and not case["full"]
    assert case["complete_pairs"] == 5 and "incomplete_pair" in case["reasons"]
    assert case["requested_delivery"]["status"] == "undecided"


@pytest.mark.parametrize("failure,total", [(None, 15), ("noise", 5), ("science", 7), ("guard", 1)])
def test_stops_and_retains_all_attempts(tmp_path, monkeypatch, failure, total):
    payload = b'{"example":1}'
    monkeypatch.setattr(bench, "fixed_input", lambda _: None)
    monkeypatch.setattr(bench, "checkout", lambda *_: None)
    monkeypatch.setattr(bench, "host_snapshot", lambda _: {"cpu_processes": ""})
    monkeypatch.setattr(bench, "host_resources", lambda _: {})
    monkeypatch.setattr(bench.subprocess, "check_output", lambda *_, **kw: "1")
    monkeypatch.setattr(bench, "monitor_host", lambda _: nullcontext(SimpleNamespace(summary={"valid": True})))

    def run(command, destination, engine, baseline, *, monitor):
        if failure == "guard":
            return {"stop_reason": "disk_floor", "exit_code": None}
        data = b"different" if failure == "science" and destination.name == "B1" else payload
        science = destination / "science.json"
        science.write_bytes(data)
        seconds = 2 if failure == "noise" and destination.name == "A0_05" else 1
        row = {"fit_seconds": seconds, "science_sha256": hashlib.sha256(data).hexdigest(),
               "builds": {}, "environment": [], "result_bytes": len(data)}
        (destination / "worker.stdout").write_text(json.dumps(row))
        return {"exit_code": 0, "process_peak_rss_bytes": 100}

    monkeypatch.setattr(bench, "guarded_observe", run)
    args = SimpleNamespace(out=tmp_path / "new", baseline=tmp_path, candidate=tmp_path, manifest=Path("known"))
    if failure:
        with pytest.raises((RuntimeError, ValueError)):
            bench.campaign(args)
    else:
        assert bench.campaign(args) == 0
        assert (args.out / "B-representative.tar.gz").is_file()
    records = read_records(args.out / "journal.jsonl")
    assert [r["record_id"] for r in records] == bench.label_sequence("default", 5, 5)[:total]
    assert ("failure" in records[-1]["metadata"]) == bool(failure)
