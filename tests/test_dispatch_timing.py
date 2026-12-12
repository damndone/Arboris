import gzip
import json

import pytest

from agent_eval.prefix_stability import dispatch_report


def panel(tmp_path, *, mismatch=False):
    task = tmp_path / "suite/ask/run/tasks/record"
    events = task / "project/workbench/agent-events"
    events.mkdir(parents=True)
    (task / "record.json").write_text(json.dumps({"conversation": {"wall_s": 39}}))
    starts = [{"reservation": str(i), "request_sha256": "same", "at": at} for i, at in enumerate([3, 30])]
    (tmp_path / "shared-serial.json").write_text(json.dumps({"starts": starts}))
    with gzip.open(task / "provider_tape.jsonl.gz", "wt") as tape:
        for i, (at, elapsed, status) in enumerate([(1, 3, 429), (24, 15, 200)]):
            print(json.dumps({"budget_reservation": str(i), "request_sha256": "other" if mismatch else "same",
                              "at": at, "elapsed_s": elapsed, "status": status}), file=tape)
    with (events / "agent_chain.jsonl").open("w") as log:
        for kind in ("message_start", "error"):
            print(json.dumps({"event_type": kind, "created_at": "1970-01-01T00:00:00+00:00",
                              "payload": {"request_id": "local"}}), file=log)
        for kind, sec in [("message_start", 1), ("message_progress", 31), ("provider_step", 39)]:
            print(json.dumps({"event_type": kind, "created_at": f"1970-01-01T00:00:{sec:02d}+00:00",
                              "payload": {"request_id": "q", "first_public_s": 32}}), file=log)


def test_registered_request_clock_excludes_rate_limiter_and_retry_gap(tmp_path):
    panel(tmp_path)
    result = dispatch_report(tmp_path)
    assert result["sums_s"]["registration_wait"] == 8
    assert result["sums_s"]["rate_limited"] == 1
    assert result["sums_s"]["retry_gap"] == 20
    assert result["median_s"]["first_activity"] == 1
    assert result["median_s"]["first_public"] == 3
    assert result["median_s"]["wall_less_identified_waits"] == 10
    assert result["sums_s"]["remaining"] == 1
    assert result["attempts"] == 2
    assert result["client_errors"] == 1, "Count client errors without charging another provider request"


def test_misaligned_dispatch_is_not_replaced_by_zero(tmp_path):
    panel(tmp_path, mismatch=True)
    with pytest.raises(ValueError, match="registration"):
        dispatch_report(tmp_path)
