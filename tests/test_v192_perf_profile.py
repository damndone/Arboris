"""Protect diagnostic resource attribution from silently promoting missing observations."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest


def test_input_registration_rejects_a_changed_committed_fixture(tmp_path):
    from perf_v192_profile import registered_input

    source = tmp_path / "fixed.csv"
    source.write_bytes(b"x\n1\n")
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    assert registered_input(source, sha)["sha256"] == sha
    source.write_bytes(b"x\n2\n")
    with pytest.raises(ValueError, match="digest"):
        registered_input(source, sha)


def test_heap_attribution_uses_largest_simultaneous_total_per_file():
    from perf_v192_profile import record_snapshot

    peaks = {}
    record_snapshot(peaks, [("alpha", 30), ("alpha", 10), ("beta", 40)])
    record_snapshot(peaks, [("alpha", 5), ("beta", 70)])
    assert peaks == {"alpha": 40, "beta": 70}
    assert "never-observed" not in peaks


def test_maximum_label_is_stable_across_json_key_order():
    from perf_v192_profile_inventory import highest

    assert highest({"wls": 4, "anova": 4}, "bytes") == highest({"anova": 4, "wls": 4}, "bytes") == "4 (anova)"


def test_inventory_covers_all_tracked_product_and_native_sources():
    from perf_v192_profile_inventory import inventory

    root = Path(__file__).resolve().parents[1]
    rows = inventory(root)
    assert rows["backend/workbench/econometrics/iv_tests.py"]["decision"] == "R4"
    assert "numpy" in rows["backend/workbench/econometrics/iv_tests.py"]["imports"]
    assert rows["native/kernels/src/lib.rs"]["decision"] == "native"
    assert rows["backend/workbench/agent/__init__.py"]["decision"] == "python"
    assert "backend/workbench/engine/packs/v186_model_families/quantile_regression.py" in rows
    assert "backend/workbench/engine/packs/multivariate/efa.py" in rows


def test_historical_elapsed_is_not_carried_across_source_edits():
    from perf_v192_profile_inventory import historical_modules

    current = {"backend/workbench/fit.py": {"sha256": "same"},
               "backend/workbench/changed.py": {"sha256": "new"}}
    old = {"metadata": {"source_sha256": {"backend/workbench/fit.py": "same",
                                         "backend/workbench/changed.py": "old"}},
           "functions": [
               {"file": "/checkout/backend/workbench/fit.py", "calls": 2, "self_s": .25, "inclusive_s": .99},
               {"file": "/checkout/backend/workbench/fit.py", "calls": 10, "self_s": .125, "inclusive_s": .8},
               {"file": "/checkout/backend/workbench/changed.py", "calls": 1, "self_s": 7, "inclusive_s": 7}]}
    assert historical_modules(current, old) == {"backend/workbench/fit.py": .375}


def test_campaign_requires_product_and_native_trees_of_the_requested_release(monkeypatch):
    import perf_v192_profile as profile

    def fake_git(*args):
        return b"changed-tree\n" if args[-1] == "HEAD:native" else b"original-tree\n"

    monkeypatch.setattr(profile, "git", fake_git)
    with pytest.raises(ValueError, match="native"):
        profile.release_trees()


def test_per_file_cpu_charges_only_owning_thread_and_cannot_exceed_process():
    import threading
    from perf_v192_profile import observe

    # Distinct code filenames make a mistaken cross-thread charge visible.
    filename = "/test/backend/workbench/foreground.py"
    worker_code = compile("sum(index * index for index in range(3500))",
                          "/test/backend/workbench/background.py", "exec")
    main_code = compile("sum(index * index for index in range(3000))", filename, "exec")

    def workload():
        t = threading.Thread(target=exec, args=(worker_code, {}))
        t.start()
        exec(main_code, {})
        t.join()
        return {}

    measured = observe(workload)
    assert measured["status"] == "completed"
    assert "backend/workbench/background.py" not in measured["main_self_cpu_s"]
    assert measured["main_self_cpu_s"]["backend/workbench/foreground.py"] > 0
    assert min(measured["main_self_cpu_s"].values()) >= 0
    assert sum(measured["main_self_cpu_s"].values()) <= measured["main_thread_cpu_s"] <= measured["process_cpu_s"]


def test_recursive_and_nested_calls_are_billed_once_and_wait_is_excluded():
    from perf_v192_profile import observe

    namespace = {}
    exec(compile("def inner(n):\n return inner(n-1) if n else sum(i*i for i in range(8000))",
                 "/tmp/backend/workbench/inner.py", "exec"), namespace)
    exec(compile("import time\ndef outer():\n inner(10)\n time.sleep(.06)\n",
                 "/tmp/backend/workbench/outer.py", "exec"), namespace)
    measured = observe(namespace["outer"])
    cpu = measured["main_self_cpu_s"]
    assert measured["status"] == "completed"
    assert 0 < cpu["backend/workbench/inner.py"] < measured["main_thread_cpu_s"]
    assert 0 <= cpu["backend/workbench/outer.py"] < .04
    assert sum(cpu.values()) <= measured["main_thread_cpu_s"]
    assert measured["elapsed_s"] - measured["main_thread_cpu_s"] >= .045


def test_new_service_threads_are_attributed_separately_when_requested():
    import threading
    from perf_v192_profile import observe

    code = compile("sum(i*i for i in range(1500))", "/tmp/backend/workbench/service_fit.py", "exec")

    def work():
        child = threading.Thread(target=exec, args=(code, {}))
        child.start()
        child.join()

    measured = observe(work, service_threads=True)
    assert "backend/workbench/service_fit.py" not in measured["main_self_cpu_s"]
    assert measured["service_self_cpu_s"]["backend/workbench/service_fit.py"] > 0
    assert sum(measured["service_self_cpu_s"].values()) + sum(measured["main_self_cpu_s"].values()) <= measured["process_cpu_s"]


def test_consumer_rejects_invalid_cpu_even_if_the_worker_reported_completed():
    from perf_v192_profile_inventory import valid_cpu
    capture = {"main_self_cpu_s": {"a": .1, "b": .05}, "service_self_cpu_s": {"c": .01},
               "main_thread_cpu_s": .16, "process_cpu_s": .2, "attribution_errors": []}
    assert valid_cpu(capture)
    for replacement in ({"a": .8}, {"a": -.1, "b": .1}, {"a": float("nan")}):
        assert not valid_cpu({**capture, "main_self_cpu_s": replacement})
    assert not valid_cpu({**capture, "service_self_cpu_s": {"c": 9.}})
    assert not valid_cpu({k: v for k, v in capture.items() if k != "main_thread_cpu_s"})
