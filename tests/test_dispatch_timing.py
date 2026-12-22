import gzip
import json

import pytest

from agent_eval.prefix_stability import dispatch_report


def panel(tmp_path, *, mismatch=False, request_ids=None):
    task = tmp_path / "suite/ask/run/tasks/record"
    events = task / "project/workbench/agent-events"
    events.mkdir(parents=True)
    (task / "record.json").write_text(json.dumps({"conversation": {"wall_s": 39}}))
    starts = [{"reservation": str(i), "request_sha256": "same", "at": at} for i, at in enumerate([3, 30])]
    (tmp_path / "shared-serial.json").write_text(json.dumps({"starts": starts}))
    with gzip.open(task / "provider_tape.jsonl.gz", "wt") as tape:
        for i, (at, elapsed, status) in enumerate([(1, 3, 429), (24, 15, 200)]):
            identity = {"client_request_id": request_ids[i], "client_attempt": i+1} if request_ids else {}
            print(json.dumps({**identity, "budget_reservation": str(i), "request_sha256": "other" if mismatch else "same",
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


@pytest.mark.parametrize("publish", ["message_update", "message_end", None])
def test_timeline_keeps_incomplete_attempts_and_visibility_distinct(tmp_path, publish):
    from agent_eval.prefix_stability import request_timeline
    task = tmp_path / "tasks/r"
    events = task / "project/workbench/agent-events"
    events.mkdir(parents=True)
    start = {"reservation": "a", "request_sha256": "id", "at": 4, "queue_s": 2, "pace_s": 0.5}
    (tmp_path / "shared-serial.json").write_text(json.dumps({"starts": [start]}))
    rows = [
        dict(client_attempt=1, at=3, transport_entered_at=5, response_headers_at=6, transport_ended_at=7,
             status=429, budget_reservation="a", request_sha256="id"),
        dict(client_attempt=2, at=12, transport_entered_at=13, response_headers_at=14, first_chunk_at=15,
             transport_ended_at=18, status=200, usage={"prompt_tokens": 5, "completion_tokens": 2}),
        dict(client_attempt=1, status=0, sent=False, transport_error="ConnectError", client_request_id="u"),
    ]
    with (task / "provider_tape.jsonl").open("w") as tape:
        for row in rows:
            print(json.dumps({"client_request_id": "q", "response_raw": "private", **row}), file=tape)
    with (events / "agent_chain_test.jsonl").open("w") as log:
        def add(at, kind, key="q", **payload):
            print(json.dumps({"created_at": f"1970-01-01T00:00:{at:02d}+00:00", "event_type": kind,
                              "payload": {"request_id": key, **payload}}), file=log)
        add(1, "message_start")
        add(14, "message_progress")
        add(15, "message_update", delta="   ")
        if publish == "message_update":
            add(16, publish, delta="private")
        add(18, "provider_step", outcome="stop", first_text_s=15, elapsed_s=17)
        if publish:
            add(19, "message_end", content="private")
        add(19, "message_start", "u")
        add(20, "provider_step", "u", outcome="stop")
        add(20, "error", "u")
        add(21, "message_end", "u", stop_reason="error", content="local notice")
        add(21, "provider_step", "no-send", outcome="not_sent")
        add(22, "tool_execution_start", tool_call_id="tool")
        add(23, "tool_execution_end", tool_call_id="tool")
    report = request_timeline(tmp_path)
    assert "private" not in json.dumps(report)
    [a, b, c] = report["attempts"]
    assert (a["status"], a["queue_s"], a["pace_s"], a["registration_s"], a["transport_s"]) == (429, 2, .5, 1, 2)
    assert (b["attempt"], b["gap_s"], b["headers_s"], b["chunk_s"], b["transport_s"]) == (2, 5, 1, 2, 5)
    assert b["queue_s"] is None and b["usage"]["unknown_cache"] and b["usage"]["output"] == 2
    assert c["sent"] is False and c["transport_s"] is None and c["request_id"] == "u"
    q, u, no_send = report["steps"]
    assert q["first_text_s"] == 15 and q["published_s"] == {None: None, "message_update": 15, "message_end": 18}[publish]
    assert u["published_s"] is None and u["notice_s"] == 2
    assert u["outcome"] == "stop" and u["delivery"] == "error" and no_send["outcome"] == "not_sent" and report["tool_spans_s"] == [1]


def test_same_payload_cannot_join_distinct_client_requests(tmp_path):
    panel(tmp_path, request_ids=["other", "q"])
    with pytest.raises(ValueError, match="retry"):
        dispatch_report(tmp_path)
