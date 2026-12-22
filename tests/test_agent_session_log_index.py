"""The session log index: same answers as a full read, fresh objects, any writer noticed."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from threading import Barrier, BrokenBarrierError

import pytest

from workbench.repository import session_log, sessions
from workbench.agent.session import EntryRef, JsonlSessionRepository


def _repo(tmp_path: Path) -> tuple[JsonlSessionRepository, str]:
    repo = JsonlSessionRepository(tmp_path / "workbench")
    session_id = "s1"
    repo.create_session(session_id, role="chain", chain_id="chain-a")
    return repo, session_id


def _full_read(repo: JsonlSessionRepository, session_id: str) -> list[dict]:
    path = repo.sessions_dir / f"{session_id}.jsonl"
    return [json.loads(line) for line in path.read_text().split("\n") if line.strip()]


def test_lookups_match_a_full_read_after_every_append(tmp_path):
    repo, sid = _repo(tmp_path)
    for i in range(30):
        repo.append(sid, "message", {"role": "user", "content": f"m{i}", "nested": {"i": [i]}})
        if i % 7 == 0:
            repo.append_once(sid, "turn_state", {"command_id": "c1", "n": i}, key="c1", stage=f"checkpoint:{i}")
        raw = _full_read(repo, sid)
        assert [e.entry_id for e in repo._read_entries(sid)] == [r["entry_id"] for r in raw]
        assert [e.to_dict() for e in repo.get_branch(sid)] == [r for r in raw]
        last = raw[-1]
        assert repo.get_entry(EntryRef(sid, last["entry_id"])).to_dict() == last
    assert repo.count_on_branch(sid, entry_type="turn_state", key="c1") == len(
        [r for r in _full_read(repo, sid) if r["entry_type"] == "turn_state"])


@pytest.mark.parametrize("action", ["entry", "metadata", "list", "raw", "index", "create", "write", "publish", "cleanup"])
def test_session_directory_aliases_never_supply_cached_or_live_entries(tmp_path, action):
    from workbench.jsonl_store import read_jsonl

    repo, sid = _repo(tmp_path)
    path = repo.sessions_dir / f"{sid}.jsonl"
    entry = repo.append(sid, "message", {"role": "user", "content": "x"})
    ref = EntryRef(sid, entry.entry_id)
    assert repo.get_entry(ref) == entry
    folder = tmp_path / "other"
    repo.sessions_dir.rename(folder)
    repo.sessions_dir.symlink_to(folder, target_is_directory=True)
    repo._append_intent_path(sid).write_bytes(b"check")
    before = {file.name: file.read_bytes() for file in folder.iterdir()}
    with pytest.raises((ValueError, OSError)):
        {
            "entry": lambda: repo.get_entry(ref),
            "metadata": lambda: repo.get_metadata(sid),
            "list": repo.list_metadata,
            "raw": lambda: read_jsonl(path),
            "index": lambda: session_log.log_index(path),
            "create": lambda: JsonlSessionRepository(repo.root),
            "write": lambda: session_log.append_line(path, entry.to_dict()),
            "publish": lambda: repo._atomic_write_json(repo._metadata_path(sid), {}),
            "cleanup": lambda: repo._clear_append_intent(sid),
        }[action]()
    assert {file.name: file.read_bytes() for file in folder.iterdir()} == before


def test_callers_get_their_own_objects(tmp_path):
    repo, sid = _repo(tmp_path)
    entry = repo.append(sid, "message", {"role": "user", "content": "x", "nested": {"list": [1]}})
    first = repo.get_entry(EntryRef(sid, entry.entry_id))
    first.payload["nested"]["list"].append(2)
    first.payload["content"] = "changed"
    again = repo.get_entry(EntryRef(sid, entry.entry_id))
    assert again.payload == {"role": "user", "content": "x", "nested": {"list": [1]}}
    assert repo.get_branch(sid)[-1].payload["nested"]["list"] == [1]


def test_a_write_by_another_writer_is_seen(tmp_path):
    repo, sid = _repo(tmp_path)
    repo.append(sid, "message", {"role": "user", "content": "a"})
    assert len(repo._read_entries(sid)) == 1
    # Another process rewrites the log (new inode, different content).
    path = repo.sessions_dir / f"{sid}.jsonl"
    other = JsonlSessionRepository(tmp_path / "workbench")
    other.append(sid, "message", {"role": "assistant", "content": "b"})
    assert [e.payload["content"] for e in repo._read_entries(sid)] == ["a", "b"]
    # A replacement that is not an append (same length, different bytes) is re-read in full.
    text = path.read_text().replace('"a"', '"z"')
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
    assert [e.payload["content"] for e in repo._read_entries(sid)] == ["z", "b"]


def test_cached_entries_notice_same_inode_rewrite_with_restored_mtime(tmp_path):
    repo, sid = _repo(tmp_path)
    repo.append(sid, "message", {"role": "user", "content": "before"})
    assert repo.last_user_text(sid) == "before"
    path = repo._session_path(sid)
    info = path.stat()
    path.write_bytes(path.read_bytes().replace(b'"before"', b'"edited"'))
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert repo.last_user_text(sid) == "edited", "Check ctime before reusing the session index"


@pytest.mark.parametrize("payload", ["missing", None])
def test_legacy_empty_message_does_not_hide_verified_receipts(tmp_path, payload):
    repo, sid = _repo(tmp_path)
    entry = repo.append(sid, "message", {}).to_dict()
    if payload == "missing":
        entry.pop("payload")
    else:
        entry["payload"] = payload
    path = repo._session_path(sid)
    path.write_text(json.dumps(entry))
    receipt = repo.append_once(sid, "message", {"content": "ok"}, key="turn", stage="result")
    assert json.loads(repo.verified_line(sid, entry_id=receipt.entry_id)) == receipt.to_dict()
    original = path.read_bytes()
    with pytest.raises(ValueError):
        repo.append(sid, "message", {"nested": [float("nan")]})
    assert path.read_bytes() == original
    assert json.loads(repo.verified_line(sid, entry_id=receipt.entry_id)) == receipt.to_dict()


def test_a_missing_parent_is_never_published(tmp_path):
    repo, sid = _repo(tmp_path)
    with pytest.raises(ValueError, match="parent"):
        repo.create_session("child", chain_id="other", role="chain", inherited_parent_ref=EntryRef(sid, "unknown"))
    assert not repo._metadata_path("child").exists()


def test_concurrent_creation_publishes_one_branch(tmp_path, monkeypatch):
    first = JsonlSessionRepository(tmp_path)
    second = JsonlSessionRepository(tmp_path)
    entered = Barrier(2)
    now = sessions._now

    def concurrent_start():
        try:
            entered.wait(0.5)
        except BrokenBarrierError:
            pass
        return now()

    def create(repository, chain):
        try:
            return repository.create_session("shared", chain_id=chain, role="chain")
        except ValueError as error:
            assert "already exists" in str(error)
            return None

    monkeypatch.setattr(sessions, "_now", concurrent_start)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(create, [first, second], ["one", "two"]))
    assert [item for item in results if item] == first.list_metadata(), "Lock the log before checking session existence"
    assert first._session_path("shared").stat().st_mode & 0o777 == 0o600


def test_interrupted_creation_can_publish_only_its_original_session(tmp_path, monkeypatch):
    repo = JsonlSessionRepository(tmp_path)
    replace = os.replace

    def fail_metadata(src, dst, **options):
        if dst == repo._metadata_path("shared").name:
            assert os.path.samestat(repo.sessions_dir.stat(), os.fstat(options["dst_dir_fd"]))
            raise OSError("injected publish failure")
        replace(src, dst, **options)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_metadata)
        with pytest.raises(OSError, match="publish failure"):
            repo.create_session("shared", chain_id="first", role="chain")
    assert not repo.list_metadata()
    rebuilt = JsonlSessionRepository(tmp_path)
    with pytest.raises(ValueError):
        rebuilt.create_session("shared", chain_id="other", role="chain")
    created = rebuilt.create_session("shared", chain_id="first", role="chain")
    assert repo.list_metadata() == [created] and repo.get_branch("shared") == []


def test_branch_after_rewind_and_last_duplicate_wins(tmp_path):
    repo, sid = _repo(tmp_path)
    first = repo.append(sid, "message", {"role": "user", "content": "1"})
    repo.append(sid, "message", {"role": "user", "content": "2"})
    repo.append(sid, "message", {"role": "assistant", "content": "answer"})
    repo.append(sid, "turn_state", {"command_id": "other"})
    assert repo.last_user_text(sid) == "2"
    assert len(repo.turn_entries(sid, "other")) == 1
    repo.rewind(sid, EntryRef(sid, first.entry_id))
    assert repo.last_user_text(sid) == "1" and not repo.turn_entries(sid, "other")
    repo.append(sid, "message", {"role": "user", "content": "3"})
    assert [e.payload["content"] for e in repo.get_branch(sid)] == ["1", "3"]
    assert len(repo._read_entries(sid)) == 5


def test_user_cursor_only_reuses_connected_history(tmp_path):
    repo, sid = _repo(tmp_path)
    first = repo.append(sid, "message", {"role": "user", "content": "one"})
    previous = repo.append(sid, "message", {"role": "user", "content": "two"})
    parent = EntryRef(sid, first.entry_id)
    repo.create_session("branch", chain_id="c", role="chain", inherited_parent_ref=parent)
    last = repo.append("branch", "message", {"role": "user", "content": "three"})
    head = EntryRef("branch", last.entry_id).to_dict()
    assert repo.user_messages_since(head, parent.to_dict()) == ([last], True)
    entries, valid = repo.user_messages_since(head, EntryRef(sid, previous.entry_id).to_dict())
    assert not valid and entries == [last, first], "Discard cursors from inactive branches"


def test_duplicate_cannot_hide_user_input_behind_an_assistant_or_cached_cursor(tmp_path):
    repo, sid = _repo(tmp_path)
    user = repo.append(sid, "message", {"role": "user", "content": "Analyze"})
    ref = EntryRef(sid, user.entry_id)
    with (repo.sessions_dir / f"{sid}.jsonl").open("a") as stream:
        print(json.dumps({**user.to_dict(), "payload": {"role": "assistant"}}), file=stream)
    for end in (None, ref.to_dict()):
        with pytest.raises(ValueError, match="unique"):
            repo.user_messages_since(ref.to_dict(), end)
    with pytest.raises(ValueError, match="unique"):
        repo.get_entry(ref, unique=True)


def test_cache_is_bounded():
    assert session_log._LOG_INDEX_LIMIT >= 1
    assert len(session_log._LOG_INDEXES) <= session_log._LOG_INDEX_LIMIT


def _replaced_log(values) -> bytes:
    """What the former read-and-replace append wrote for the same entries."""
    return b"".join((json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
                    for value in values)


def test_in_place_appends_write_the_bytes_replacement_wrote(tmp_path):
    repo, sid = _repo(tmp_path)
    path = repo.sessions_dir / f"{sid}.jsonl"
    repo.append(sid, "message", {"role": "user", "content": "首条   é"})
    first_inode = path.stat().st_ino
    for i in range(5):
        repo.append(sid, "message", {"role": "assistant", "content": f"回答 {i}", "n": [i, 1.5, None]})
        repo.append_once(sid, "turn_state", {"command_id": "c1", "i": i}, key="c1", stage=f"checkpoint:{i}")
    assert path.stat().st_ino == first_inode
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.read_bytes() == _replaced_log(_full_read(repo, sid))
    assert [e.to_dict() for e in repo.get_branch(sid)] == _full_read(repo, sid)


def test_an_unfinished_last_line_is_unseen_and_the_next_append_removes_it(tmp_path):
    repo, sid = _repo(tmp_path)
    repo.append(sid, "message", {"role": "user", "content": "a"})
    path = repo.sessions_dir / f"{sid}.jsonl"
    committed = path.read_bytes()
    with path.open("ab") as handle:
        handle.write(b'{"entry_id": "torn", "payload": {"con')
    assert [e.payload["content"] for e in repo.get_branch(sid)] == ["a"]
    repo.append(sid, "message", {"role": "assistant", "content": "b"})
    assert path.read_bytes().startswith(committed) and b"torn" not in path.read_bytes()
    assert [e.payload["content"] for e in repo.get_branch(sid)] == ["a", "b"]


@pytest.mark.parametrize("tail", [b"[]", b'{"broken":#', b'{"bad":true}', b"null", b'{"field":"\xff'])
def test_bad_session_tail_is_never_discarded_or_extended(tmp_path, tail):
    repo, sid = _repo(tmp_path)
    repo.append(sid, "message", {"role": "user", "content": "original"})
    path = repo._session_path(sid)
    damaged = path.read_bytes() + tail
    path.write_bytes(damaged)
    original = repo.get_metadata(sid)
    with pytest.raises(ValueError):
        repo.append(sid, "message", {"role": "assistant", "content": "later"})
    assert path.read_bytes() == damaged and repo.get_metadata(sid) == original
    with pytest.raises(ValueError):
        repo.get_branch(sid)


def test_torn_utf8_character_repairs_only_the_incomplete_suffix(tmp_path):
    repo, sid = _repo(tmp_path)
    repo.append(sid, "message", {"content": "ok"})
    path = repo._session_path(sid)
    prefix = path.read_bytes()
    path.write_bytes(prefix + '{"payload":{"content":"测'.encode()[:-1])
    assert len(repo.get_branch(sid)) == 1
    repo.append(sid, "message", {"content": "retry"})
    assert path.read_bytes().startswith(prefix)
    assert [e.payload["content"] for e in repo.get_branch(sid)] == ["ok", "retry"]


def test_warm_appends_reuse_immutable_bytes_and_release_on_eviction(tmp_path, monkeypatch):
    repo, sid = _repo(tmp_path)
    path = repo._session_path(sid)
    first = repo.append(sid, "message", {"content": "x" * 65536})
    initial = session_log.log_index(path)
    for i in range(4):
        repo.append_once(sid, "message", {"content": i}, key="turn", stage=str(i))
    updated = session_log.log_index(path)
    assert len(initial.offsets) == 1 and len(updated.offsets) == 5
    assert initial.offsets[0][0] is updated.offsets[0][0], "Share committed log bytes across immutable indexes"
    assert initial.line(0) == updated.line(0)
    monkeypatch.setattr(session_log, "_LOG_BYTES_LIMIT", 1)
    repo.append(sid, "message", {"content": "ok"})
    assert repo.get_branch(sid)[0] == first
    assert str(path.absolute()) not in session_log._LOG_INDEXES, "Evict oversized histories by retained bytes"


def test_zero_length_write_is_recoverable_without_advancing_the_branch(tmp_path, monkeypatch):
    repo, sid = _repo(tmp_path)
    before = repo.get_metadata(sid)
    payload = {"content": "only once"}
    def stop(fd, data):
        raise AssertionError("Detect an empty write immediately")


    with monkeypatch.context() as patch:
        def empty(fd, data):
            patch.setattr(os, "write", stop)
            return 0
        patch.setattr(os, "write", empty)
        with pytest.raises(OSError):
            repo.append_once(sid, "message", payload, key="turn", stage="message")
    assert repo.get_metadata(sid) == before
    entry = repo.append_once(sid, "message", payload, key="turn", stage="message")
    assert repo.get_branch(sid) == [entry]


def test_a_complete_last_line_without_newline_is_kept(tmp_path):
    repo, sid = _repo(tmp_path)
    repo.append(sid, "message", {"role": "user", "content": "a"})
    path = repo.sessions_dir / f"{sid}.jsonl"
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    assert [e.payload["content"] for e in repo._read_entries(sid)] == ["a"]
    repo.append(sid, "message", {"role": "assistant", "content": "b"})
    assert [e.payload["content"] for e in repo.get_branch(sid)] == ["a", "b"]
    assert path.read_bytes().count(b"\n") == 2


def test_session_offsets_survive_crlf_blank_lines_and_non_ascii_appends(tmp_path):
    repo, sid = _repo(tmp_path)
    message = "测量\u2028é\u0085📈" * 512
    entry = repo.append(sid, "message", {"role": "user", "content": message})
    path = repo.sessions_dir / f"{sid}.jsonl"
    path.write_bytes(b" \r\n" + path.read_bytes().replace(b"\n", b"\r\n") + b"\n")
    before = session_log.log_index(path)
    assert not hasattr(before, "lines"), "Keep log byte offsets instead of retaining every decoded payload"
    assert json.loads(before.line(-1)) == entry.to_dict()
    repo.append(sid, "message", {"role": "assistant", "content": "ok"})
    after = session_log.log_index(path)
    assert after.offsets[:-1] == before.offsets
    assert [json.loads(after.line(i)) for i in range(len(after.offsets))] == _full_read(repo, sid)
