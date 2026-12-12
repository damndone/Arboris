"""The A01 baseline is a read-only, hash-pinned replay of recorded wire exchanges."""
from __future__ import annotations

import gzip
import hashlib
import json
import socket

import pytest

import agent_eval_v192_sentinel as audit


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def event(kind, **payload):
    return {"entry_type": kind, "payload": payload}


def test_refusal_denominator_is_unique_calls_and_requires_explicit_false():
    success = {"ok": True, "output": {"error": "nested contract feedback"}}
    failure = {"ok": False, "error": "invalid_tool_arguments", "error_details": [
        {"constraint": "type", "message": "changes: broken JSON at char 8"}]}
    entries = [event("message", role="assistant", tool_calls=[
        {"tool_call_id": "a", "tool_id": "run_operation"}, {"tool_call_id": "b", "tool_id": "update_plan"}]),
        event("tool_receipt", tool_call_id="a", tool_id="run_operation", tool_result=failure),
        event("message", role="tool", tool_call_id="a", name="run_operation", content=json.dumps(failure)),
        event("message", role="tool", tool_call_id="b", name="update_plan", content=json.dumps(success))]
    results = audit.tool_results(entries)
    assert list(results) == ["a", "b"]
    assert results["a"]["entry"] == 2
    assert audit.refusal_cause(results["a"]["result"]) == "malformed_json"
    assert results["b"]["result"] == success
    with pytest.raises(ValueError, match="disagree"):
        audit.tool_results(entries + [event("tool_receipt", tool_call_id="a", tool_id="run_operation", tool_result=success)])


def test_fragmented_sse_calls_are_joined_once_and_without_parsing_reasoning():
    pieces = [{"tool_calls": [{"index": 0, "id": "call-x", "function": {"name": "run_", "arguments": "{"}}]},
              {"tool_calls": [{"index": 0, "function": {"name": "operation", "arguments": "}"}}]},
              {"reasoning_content": "private"}, {"content": "done"}]
    response = "".join("data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n\n" for delta in pieces)
    assert audit.response_calls(response + "data: [DONE]\n") == [("call-x", "run_operation")]


def test_wire_measurement_partitions_exact_utf8_bytes_and_keeps_unknown_cache_unknown():
    messages = [{"role": "system", "content": "中\n\""}, {"role": "tool", "content": "{}"}]
    request = {"model": "test", "messages": messages, "tools": [{"type": "function"}]}
    wire = encoded(request)
    row = {"request": request, "request_bytes": len(wire), "request_sha256": hashlib.sha256(wire).hexdigest(),
           "usage": {"prompt_tokens": 23, "completion_tokens": 1}}
    measured = audit.measure_request(row)
    assert sum(measured["bytes"].values()) == len(wire)
    assert measured["bytes"]["system"] == len(encoded(messages[0]))
    assert measured["bytes"]["tools"] == len(encoded(request["tools"]))
    assert measured["cached"] is None and measured["prompt"] == 23
    with pytest.raises(ValueError, match="wire"):
        audit.measure_request({**row, "request_bytes": len(wire) + 1})


def test_prefix_tracks_message_change_and_toolset_change_independently():
    a = {"messages": [{"role": "system", "content": "one"}, {"role": "user", "content": "q"}], "tools": []}
    b = {**a, "messages": a["messages"] + [{"role": "tool", "content": "x"}], "tools": ["new"]}
    transition = audit.prefix_change(a, b)
    assert transition["shared_messages"] == 2 and transition["append_only"] and transition["tools_changed"]
    c = {**b, "messages": [{"role": "system", "content": "other"}]}
    transition = audit.prefix_change(b, c)
    assert transition["shared_messages"] == 0 and not transition["append_only"] and not transition["tools_changed"]


def test_logical_tape_digest_survives_gzip_and_catches_changed_evidence(tmp_path):
    raw = b'{"one":1}\n{"two":2}\n'
    plain = tmp_path / "plain.jsonl"
    plain.write_bytes(raw)
    compressed = tmp_path / "compacted.jsonl.gz"
    compressed.write_bytes(gzip.compress(raw))
    assert audit.tape_digest(plain) == audit.tape_digest(compressed) == hashlib.sha256(raw).hexdigest()
    requests = []
    audit.tape_digest(compressed, request_pins=requests)
    assert requests == []
    pins = {"qr_record_set_sha256": "a", "positions": [{"id": "case", "requests": 2}]}
    audit.verify_pins(pins, pins)
    with pytest.raises(ValueError, match="changed"):
        audit.verify_pins({**pins, "positions": [{"id": "case", "requests": 1}]}, pins)


def test_sentinel_rejects_changed_answer_count_before_serving_a_reply(tmp_path, monkeypatch):
    record = tmp_path / "record.json"
    record.write_bytes(b"{}")
    source = tmp_path / "provider_tape.jsonl"
    source.write_bytes(b'{"status":429}\n{"status":200,"request_sha256":"head"}\n')
    manifest = tmp_path / "manifest.json"
    manifest.write_bytes(encoded({"positions": [{"id": "case", "directory": ".", "requests": 2,
        "record_sha256": hashlib.sha256(record.read_bytes()).hexdigest(), "tape_sha256": audit.tape_digest(source)}]}))
    monkeypatch.setattr(audit, "MANIFEST", manifest)
    with pytest.raises(ValueError, match="answered exchange count changed"):
        with audit.replay_position(tmp_path, "case"):
            pytest.fail("Do not expose a reply until the pinned count agrees")


def test_checked_in_sentinel_baseline_is_self_consistent():
    manifest = json.loads(audit.MANIFEST.read_text())
    positions = manifest["positions"]
    assert len({p["id"] for p in positions}) == len(positions) == 10
    assert [p["requests"] for p in positions] == [16, 25, 26, 19, 15, 15, 9, 17, 8, 13]
    for p in positions:
        assert all(len(p[key]) == 64 for key in ("record_sha256", "tape_sha256"))
    assert len(manifest["qr_record_set_sha256"]) == 64


@pytest.fixture
def offline_source(monkeypatch):
    if not audit.DEFAULT_SOURCE.is_dir():
        pytest.skip("v1.9.1 raw sentinel recordings are not mounted")

    def forbid_connect(*args, **kwargs):
        pytest.fail("offline replay attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", forbid_connect)
    return audit.DEFAULT_SOURCE


def test_real_sentinel_replay_when_evidence_is_mounted(offline_source):
    data = audit.collect(offline_source)
    audit.verify_pins(data["pins"], json.loads(audit.MANIFEST.read_text()))
    qr = data["qr"]
    assert (qr["positions"], qr["calls"], len(qr["refusals"]), qr["nested_errors"]) == (55, 226, 26, 2)
    positions = data["positions"]
    assert sum(len(p["requests"]) for p in positions) == 163
    assert sum(r["prompt"] for p in positions[:5] for r in p["requests"]) == 6277550
    assert positions[5]["requests"][13]["action"] == "review"
    assert set(r["category"] for p in positions[:6] for r in p["requests"]) == {
        "plan", "read", "proposal", "resume", "retry", "finish"}
    assert sum(r["cause"] in {"legacy_proposal_ref", "unbound_plan_step"} for r in qr["refusals"]) == 4
    assert {pair["shared_messages"] for pair in data["first_request_pairs"]} == {4}
    assert sum(not t["append_only"] for p in positions[:5] for t in p["prefix"]) == 0


def test_product_replay_serves_every_pinned_reply_offline(offline_source):
    manifest = json.loads(audit.MANIFEST.read_bytes())
    for pin in manifest["positions"]:
        with audit.replay_position(offline_source, pin["id"]) as tape:
            assert len(tape.queue) == pin["requests"]
            path = audit.recording_path(offline_source / pin["directory"])
            with audit.open_tape(path) as source:
                for count, line in enumerate(source, 1):
                    expected = json.loads(line)
                    assert tape.queue[0] == {"request_sha256": expected["request_sha256"]}
                    reply = tape.take(expected["request_sha256"])
                    assert reply == expected and reply["response_raw"] and reply["status"] == 200
                    assert len(tape.queue) == pin["requests"] - count
                assert count == pin["requests"]
            assert tape.mismatches == 0
            with pytest.raises(RuntimeError, match="no recorded response"):
                tape.take("exhausted")
    with pytest.raises(ValueError, match="not in the fixed set"):
        with audit.replay_position(offline_source, "unknown"):
            pytest.fail("unregistered position")
