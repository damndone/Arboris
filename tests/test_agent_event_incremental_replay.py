"""Polling an event log reads only what is new, and a reader never edits the log.

2026-11-06 risk review, finding 7: replay read and parsed the whole JSONL log on every poll, so
an idle 50,000-event session cost about 118 ms per poll with nothing new to return.
"""
from __future__ import annotations

import json

import pytest

from workbench.agent import events as events_module
from workbench.agent.events import AgentEventStream


def _stream(tmp_path, count):
    stream = AgentEventStream(tmp_path)
    for index in range(count):
        stream.emit("s", "token", {"i": index})
    return stream


def test_an_idle_poll_parses_nothing(tmp_path, monkeypatch):
    stream = _stream(tmp_path, 200)
    last = stream.replay("s")[-1].seq
    parsed = []
    original = events_module.json.loads
    monkeypatch.setattr(events_module.json, "loads", lambda raw, *a, **k: parsed.append(1) or original(raw, *a, **k))
    for _ in range(5):
        assert stream.replay("s", after_seq=last) == []
        assert AgentEventStream(tmp_path, create=False).replay("s", after_seq=last) == []
    assert not parsed, f"Reuse validated event offsets across requests, decoded {len(parsed)} old rows"
    added = AgentEventStream(tmp_path).emit("s", "end", {})
    assert AgentEventStream(tmp_path).replay("s", after_seq=last) == [added]
    assert len(parsed) == 1


def test_index_retention_bounds_do_not_force_a_warm_writer_to_scan_the_log(tmp_path, monkeypatch):
    monkeypatch.setattr(events_module, "_INDEX_BYTES", 1)
    writer = _stream(tmp_path, 10)
    decoded = []
    original = events_module._decode
    monkeypatch.setattr(events_module, "_decode", lambda raw, sid: decoded.append(len(raw)) or original(raw, sid))
    done = writer.emit("s", "end", {})
    assert not decoded, "Keep one active oversized index local to its writer"
    assert AgentEventStream(tmp_path).replay("s", after_seq=10) == [done]
    assert len(decoded) == 11, "Drop oversized indexes between HTTP requests"


def test_a_poll_returns_exactly_the_new_events(tmp_path):
    stream = _stream(tmp_path, 50)
    assert [event.seq for event in stream.replay("s", after_seq=47)] == [48, 49, 50]
    stream.emit("s", "token", {"i": 50})
    assert [event.payload["i"] for event in stream.replay("s", after_seq=50)] == [50]
    assert [event.seq for event in stream.replay("s")] == list(range(1, 52))


def test_another_process_s_half_written_line_is_left_alone_and_read_once_complete(tmp_path):
    stream = _stream(tmp_path, 3)
    path = tmp_path / "agent-events" / "s.jsonl"
    whole = json.dumps({"schema_version": "agent.event.v1", "event_id": "x", "session_id": "s", "seq": 4,
                        "event_type": "token", "payload": {}, "command_id": None, "created_at": "t"},
                       sort_keys=True) + "\n"
    with path.open("ab") as handle:
        handle.write(whole[:20].encode())
    before = path.read_bytes()
    assert [event.seq for event in stream.replay("s", after_seq=2)] == [3]
    assert path.read_bytes() == before
    with path.open("ab") as handle:
        handle.write(whole[20:].encode())
    assert [event.seq for event in stream.replay("s", after_seq=3)] == [4]


@pytest.mark.parametrize("level", ["workbench", "agent-events"])
@pytest.mark.parametrize("action", ["delete", "read", "idle", "reopen", "retry", "append", "create"])
def test_event_journal_never_follows_a_replaced_directory(tmp_path, level, action):
    root = tmp_path / "workbench"
    stream = _stream(root, 2)
    event = stream.replay("s")[0]
    folder = root if level == "workbench" else stream.events_dir
    other = tmp_path / "other"
    folder.rename(other)
    folder.symlink_to(other, target_is_directory=True)

    def snapshot():
        return {p.relative_to(other): p.read_bytes() for p in other.rglob("*") if p.is_file()}

    before = snapshot()
    with pytest.raises(ValueError if action == "delete" else (ValueError, OSError)):
        if action == "delete":
            stream.delete("s")
        elif action == "read":
            stream.replay("s")
        elif action == "idle":
            stream.replay("s", after_seq=2)
        elif action == "reopen":
            AgentEventStream(root, create=False).replay("s")
        elif action == "retry":
            stream.emit("s", event.event_type, event.payload, event_id=event.event_id)
        elif action == "append":
            stream.emit("s", "message", {"i": 3})
        else:
            AgentEventStream(root).emit("new", "message", {"i": 1})
    assert snapshot() == before, "bind locks, reads and writes to a private journal directory"


def test_a_rewritten_shorter_log_is_indexed_again(tmp_path):
    stream = _stream(tmp_path, 10)
    stream.replay("s")
    stream.delete("s")
    for index in range(2):
        stream.emit("s", "token", {"i": index})
    assert [event.seq for event in stream.replay("s")] == [1, 2]


def test_a_fresh_reader_sees_the_same_events_as_the_writer(tmp_path):
    writer = _stream(tmp_path, 30)
    reader = AgentEventStream(tmp_path)
    assert [event.event_id for event in reader.replay("s", after_seq=10)] == \
        [event.event_id for event in writer.replay("s", after_seq=10)]


def test_a_log_deleted_and_rewritten_by_another_stream_is_indexed_again(tmp_path):
    reader = _stream(tmp_path, 5)
    assert [event.payload["i"] for event in reader.replay("s")] == [0, 1, 2, 3, 4]
    other = AgentEventStream(tmp_path)  # e.g. run deletion, in another instance or process
    other.delete("s")
    for index in range(10, 16):  # the same line lengths, one line longer
        other.emit("s", "token", {"i": index})
    assert [event.payload["i"] for event in reader.replay("s")] == [10, 11, 12, 13, 14, 15]
    assert [event.payload["i"] for event in reader.replay("s", after_seq=5)] == [15]


@pytest.mark.parametrize("separator", [b"", b"\n"])
def test_interrupted_event_preserves_the_existing_fragment_and_all_committed_events(tmp_path, separator):
    stream = _stream(tmp_path, 2)
    path = tmp_path / "agent-events" / "s.jsonl"
    before = path.read_bytes() + b'{"prefix":{"k":[3,' + separator
    path.write_bytes(before)
    assert AgentEventStream(tmp_path).emit("s", "done", {}).seq == 3
    assert path.read_bytes().startswith(before)
    assert [e.seq for e in AgentEventStream(tmp_path).replay("s")] == [1, 2, 3]


def test_a_legacy_last_event_owns_its_identity_before_and_after_a_retry(tmp_path):
    writer = AgentEventStream(tmp_path)
    first = writer.emit("s", "token", {"text": "a\u2028b"}, event_id="a")
    path = tmp_path / "agent-events" / "s.jsonl"
    before = path.read_bytes().rstrip(b"\n")
    path.write_bytes(before)
    stream = AgentEventStream(tmp_path)
    assert stream.replay("s") == [first]
    assert stream.emit("s", "token", first.payload, event_id="a") == first
    assert path.read_bytes() == before, "A retry must not repair or repeat a committed legacy event"
    next_event = stream.emit("s", "end", {}, event_id="b")
    assert next_event.seq == 2
    assert path.read_bytes().startswith(before + b"\n{")
    assert [e.seq for e in AgentEventStream(tmp_path).replay("s")] == [1, 2]


def test_retry_after_lost_publish_receipt_keeps_one_durable_identity(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from workbench.repository import session_events

    journal = session_events.journal

    @contextmanager
    def lost_receipt(*args, **kwargs):
        with journal(*args, **kwargs) as publish:
            def fail_after_write(row):
                publish(row)
                raise OSError("lost receipt")

            yield fail_after_write

    stream = _stream(tmp_path, 2)
    with monkeypatch.context() as patch:
        patch.setattr(session_events, "journal", lost_receipt)
        with pytest.raises(OSError, match="lost receipt"):
            stream.emit("s", "end", {}, event_id="last")
    path = tmp_path / "agent-events" / "s.jsonl"
    before = path.read_bytes()
    for reader in stream, AgentEventStream(tmp_path):
        assert reader.emit("s", "end", {}, event_id="last").seq == 3
        assert reader.replay("s", after_seq=2)[0].event_id == "last"
        assert path.read_bytes() == before


def test_retry_seeks_one_record_and_idle_polls_do_not_touch_old_payloads(tmp_path, monkeypatch):
    writer = _stream(tmp_path, 30)
    events = writer.replay("s")
    chosen = events[8]
    original = json.loads
    decoded = []

    def observe(row, *args, **kwargs):
        value = original(row, *args, **kwargs)
        if isinstance(value, dict) and "event_id" in value:
            decoded.append(value["event_id"])
        return value

    monkeypatch.setattr(json, "loads", observe)
    assert writer.emit("s", chosen.event_type, chosen.payload, event_id=chosen.event_id) == chosen
    assert writer.replay("s", after_seq=30) == []
    assert decoded == [chosen.event_id], "Index retries by byte offset instead of replaying a whole conversation"
    reader = AgentEventStream(tmp_path)
    assert reader.replay("s") == events
    assert decoded[1:] == [item.event_id for item in events]
    added = writer.emit("s", "token", {"i": 30})
    decoded.clear()
    assert reader.replay("s", after_seq=30) == [added]
    assert decoded == [added.event_id], "Keep another subscriber's index valid across a normal event append"


@pytest.mark.parametrize("broken", [b'{"event_id":]', b'{"seq":1,"seq":2}\n', b'{"event_id":"\xe8', b"null\n"])
def test_a_torn_or_ambiguous_stream_is_never_edited_to_admit_an_event(tmp_path, broken):
    stream = _stream(tmp_path, 3)
    path = tmp_path / "agent-events" / "s.jsonl"
    before = path.read_bytes() + broken
    path.write_bytes(before)
    with pytest.raises(ValueError):
        stream.emit("s", "end", {})
    assert path.read_bytes() == before, "Reconcile the broken stream before accepting another event"


def test_replacing_same_length_history_cannot_reuse_a_stale_event_key(tmp_path):
    stream = AgentEventStream(tmp_path)
    stream.emit("s", "token", {}, event_id="old")
    path = tmp_path / "agent-events" / "s.jsonl"
    path.write_bytes(path.read_bytes().replace(b'"old"', b'"new"'))
    assert stream.emit("s", "token", {}, event_id="old").seq == 2
    assert [event.event_id for event in stream.replay("s")] == ["new", "old"]


@pytest.mark.parametrize("read_first", [True, False])
def test_replacing_and_growing_history_in_place_invalidates_old_offsets(tmp_path, read_first):
    stream = AgentEventStream(tmp_path)
    stream.emit("s", "token", {}, event_id="old")
    path = tmp_path / "agent-events" / "s.jsonl"
    path.write_bytes(path.read_bytes().replace(b'"old"', b'"new"') + b"\n")
    before = path.read_bytes()
    if read_first:
        assert [e.event_id for e in stream.replay("s")] == ["new"]
    assert stream.emit("s", "token", {}, event_id="new").seq == 1
    assert path.read_bytes() == before


def test_rewrite_inside_a_growing_stream_invalidates_both_subscribers(tmp_path):
    writer = AgentEventStream(tmp_path)
    for key in ("first", "middle", "last"):
        writer.emit("s", "token", {}, event_id=key)
    reader = AgentEventStream(tmp_path)
    assert len(reader.replay("s")) == 3
    path = tmp_path / "agent-events" / "s.jsonl"
    replacement = path.read_bytes().replace(b'"middle"', b'"edited"') + b"\n"
    path.write_bytes(replacement)
    assert writer.emit("s", "token", {}, event_id="edited").seq == 2, "Reindex a generation without a known append"
    assert path.read_bytes() == replacement
    assert reader.replay("s", after_seq=3) == []
    assert [e.event_id for e in reader.replay("s", after_seq=1)] == ["edited", "last"]


def test_a_repeated_identity_must_describe_the_same_event(tmp_path):
    stream = AgentEventStream(tmp_path)
    original = stream.emit("s", "result", {"ok": True}, command_id="c", event_id="r")
    path = tmp_path / "agent-events" / "s.jsonl"
    original_line = path.read_bytes()
    with pytest.raises(ValueError):
        stream.emit("s", "result", {"ok": 1}, command_id="c", event_id="r")
    assert path.read_bytes() == original_line
    path.write_bytes(original_line * 2)
    reader = AgentEventStream(tmp_path)
    assert reader.replay("s") == reader.replay("s") == [original]
    assert reader.emit("s", "result", {"ok": True}, command_id="c", event_id="r") == original
    assert path.read_bytes() == original_line * 2
    with path.open("ab") as out:
        out.write(original_line.replace(b'true', b'false'))
    with pytest.raises(ValueError):
        reader.replay("s")


def test_readers_handle_blank_legacy_logs_and_reject_cross_session_records(tmp_path):
    stream = AgentEventStream(tmp_path)
    path = tmp_path / "agent-events" / "s.jsonl"
    path.write_bytes(b" \n")
    assert stream.replay("s", after_seq=-1) == []
    other = stream.emit("t", "result", {})
    path.write_bytes(json.dumps(other.to_dict()).encode())
    with pytest.raises(ValueError):
        stream.replay("s")
