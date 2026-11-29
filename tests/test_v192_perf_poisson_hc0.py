"""Exercise the campaign lifecycle using receipt fixtures, without fitting or observing a host."""
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import perf_v192_poisson_hc0 as bench
from perf_evidence import read_records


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
