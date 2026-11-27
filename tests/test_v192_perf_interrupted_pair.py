"""A stopped optional-IV window must classify all journaled observations."""
import json

from perf_evidence import append_record, read_records
from perf_v192_resource_window import Window, label_sequence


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
