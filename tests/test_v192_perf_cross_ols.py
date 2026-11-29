import json

import pytest

from perf_v192_cross_ols import compare, identity, read_r, registration


def test_alignment_requires_terms_and_effective_sample():
    result = read_r("12\t11\t9\t0.02\t0.01\tR\nIntercept\t1.4\nx\t0.9\n")
    pair = {"arboris": dict(result), "r": result}
    assert compare(pair, 12, ["x"]) == {"Intercept": 0, "x": 0}
    pair["arboris"].update(nobs=10, df=8)
    with pytest.raises(ValueError, match="effective sample"):
        compare(pair, 12, ["x"])
    with pytest.raises(ValueError, match="coefficient terms"):
        compare(pair, 12, ["different"])


def test_registration_requires_unchanged_unweighted_source(tmp_path):
    source = tmp_path / "a.csv"
    source.write_text("y,x\n1,2\n")
    manifest = tmp_path / "source.json"
    item = dict(case="ols", kwargs=dict(model_type="ols", y="y", x=["x"]),
                source=str(source), source_stat=identity(source), sha256="a" * 64)
    manifest.write_text(json.dumps(item))
    assert registration(manifest) == item
    item["kwargs"]["analysis_weight"] = "w"
    manifest.write_text(json.dumps(item))
    with pytest.raises(ValueError, match="unweighted"):
        registration(manifest)
    source.write_text("y,x\n1,2\n3,4\n")
    with pytest.raises(ValueError, match="source changed"):
        registration(manifest)


def test_hc3_reference_requires_all_standard_errors():
    from perf_v192_cross_ols import read_reference

    with pytest.raises(ValueError, match="external result fields"):
        read_reference("12\t11\t9\t0\t0\tStata MP 18\nIntercept\t1\n", "hc3")
    parsed = read_reference("12\t11\t9\t0\t0\tStata MP 18\nIntercept\t1\t.1\nx\t2\t.2\n", "hc3")
    candidate = {**parsed, "standard_errors": {"Intercept": .1, "x": .3}}
    errors = compare({"arboris": candidate, "stata": parsed}, 12, ["x"], "stata", "standard_errors")
    assert errors["x"] == pytest.approx(.1)


def test_pin_only_device_change_checks_digest_and_preserves_source(tmp_path):
    import hashlib

    from perf_v192_cross_ols import pin_registration

    data = tmp_path / "ols.csv"
    data.write_bytes(b"y,x\n1,2\n")
    before = identity(data)
    old = {**before, "device": 0}
    item = dict(case="ols", kwargs={"model_type": "ols", "y": "y", "x": ["x"]},
                source=str(data), source_stat=old, sha256=hashlib.sha256(data.read_bytes()).hexdigest())
    manifest = tmp_path / "original.json"
    manifest.write_text(json.dumps(item))
    pin_registration(manifest, tmp_path / "new")
    pinned = registration(tmp_path / "new/source.json")
    assert pinned["source_stat"] == before
    assert pinned["original_source_stat"] == old
    assert json.loads(manifest.read_text()) == item
    item["sha256"] = "b" * 64
    manifest.write_text(json.dumps(item))
    with pytest.raises(ValueError, match="digest"):
        pin_registration(manifest, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


def test_live_budget_kills_worker_and_child_group(tmp_path, monkeypatch):
    import subprocess
    import sys
    import perf_v192_cross_guard as guard

    host = {"free_bytes": {"data": 20 * 1024**3}, "swap_used_bytes": 0}
    monkeypatch.setattr(guard, "host_resources", lambda out: host)
    # Trigger the resource threshold only after the child is alive and has touched its allocation.
    child = ("import os,time,pathlib; pathlib.Path('child').write_text(str(os.getpid())); "
             "hold=bytearray(48*1024**2); time.sleep(15)")
    leader = f"import subprocess,sys; subprocess.run([sys.executable, '-c', {child!r}])"
    result = guard.guarded_observe([sys.executable, "-c", leader], tmp_path, "worker", host, budget=40 * 1024**2)
    assert result["stop_reason"] == "group_rss_limit"
    assert result["exit_code"] < 0
    pid = int((tmp_path / "child").read_text())
    state = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
    assert state.returncode == 1 or state.stdout.strip().startswith("Z")
    assert result["process_seconds"] < 12
    samples = [json.loads(s) for s in (tmp_path / "worker.resources.jsonl").read_text().splitlines()]
    assert samples[-2]["rss_bytes"] >= result["budget_bytes"]
    assert samples[-1]["stop_reason"] == result["stop_reason"]


def test_budget_preflight_and_volume_thresholds(tmp_path, monkeypatch):
    import perf_v192_cross_guard as guard

    baseline = {"free_bytes": {"data": guard.MIN_FREE_BYTES + guard.BUDGET - 1}, "swap_used_bytes": 0}
    monkeypatch.setattr(guard, "host_resources", lambda out: baseline)
    result = guard.guarded_observe(["never-launched"], tmp_path, "refused", baseline)
    assert result["exit_code"] is None and result["stop_reason"] == "disk_reserve"
    assert "disk_reserve" in (tmp_path / "refused.resources.jsonl").read_text()
    assert guard.limit_reason({**baseline, "swap_used_bytes": 10}, baseline, 10) == "swap_growth_limit"
    free = baseline["free_bytes"]["data"]
    assert guard.limit_reason({**baseline, "free_bytes": {"data": free - 10}}, baseline, 10) == "volume_growth_limit"


def test_supervisor_observes_normal_exit(tmp_path, monkeypatch):
    import sys
    import perf_v192_cross_guard as guard

    host = {"free_bytes": {"data": 20 * 1024**3}, "swap_used_bytes": 0}
    monkeypatch.setattr(guard, "host_resources", lambda out: host)
    result = guard.guarded_observe([sys.executable, "-c", "print(123)"], tmp_path, "ok", host)
    assert result["exit_code"] == 0 and "stop_reason" not in result
    assert result["process_peak_rss_bytes"] > 0
    assert (tmp_path / "ok.stdout").read_text().strip() == "123"


def test_registered_driver_preserves_refusal_before_worker(tmp_path, monkeypatch):
    import sys
    import perf_v192_cross_guard as guard
    import perf_v192_cross_ols as driver

    source = tmp_path / "source.csv"
    source.write_text("y,x\n1,2\n")
    manifest = tmp_path / "source.json"
    manifest.write_text(json.dumps(dict(case="ols", rows=1, kwargs=dict(model_type="ols", y="y", x=["x"]),
                                        source=str(source), source_stat=identity(source), sha256="a" * 64)))
    host = {"free_bytes": {"data": guard.MIN_FREE_BYTES}, "swap_used_bytes": 0}
    monkeypatch.setattr(driver, "host_resources", lambda out: host)
    monkeypatch.setattr(guard, "host_resources", lambda out: host)
    monkeypatch.setattr(driver, "require_idle", lambda: None)
    monkeypatch.setattr(driver, "reference_command", lambda *args: ["never-launched"])
    out = tmp_path / "reports"
    monkeypatch.setattr(sys, "argv", ["cross", "--manifest", str(manifest), "--out", str(out)])
    assert driver.main() == 1
    report = json.loads((out / "comparison.json").read_text())
    assert report["status"] == "failed"
    assert list(report["runs"]) == ["arboris"]
    assert report["runs"]["arboris"]["stop_reason"] == "disk_reserve"
    assert not list(out.glob("*.stdout"))
