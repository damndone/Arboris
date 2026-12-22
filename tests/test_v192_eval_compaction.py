import gzip
import json
import os
import shutil
import stat
import subprocess
import sys

import pytest

from scripts.agent_eval import compact_rounds as compact


@pytest.mark.parametrize("same", [True, False])
def test_existing_gzip_preserves_evidence(tmp_path, same):
    tape = tmp_path / "provider_tape.jsonl"
    tape.write_bytes(b"0123" * 20_000)
    target = tape.with_suffix(".jsonl.gz")
    target.write_bytes(gzip.compress(tape.read_bytes() if same else b"other"))
    original = target.read_bytes()
    result = compact.compact(tmp_path, set())
    assert target.read_bytes() == original
    assert tape.exists() != same
    assert bool(result["tape_bytes_saved"]) == same
    if same:
        records = read_records(tmp_path)
        assert [r for r in records if r["kind"] == "tape"][-1]["sha256"] == compact.digest(target, gzip.open)
        assert not compact.compact(tmp_path, set())["tape_bytes_saved"]


def read_records(root):
    return [json.loads(line) for line in next(root.glob("compaction-*.jsonl")).read_text().splitlines()]


def test_small_transcripts_only_compact_in_closed_replays(tmp_path, monkeypatch):
    names = ("record.json", "conversation-progress.json", "project/workbench/agent-sessions/agent_chain_x.jsonl")
    for state in ("closed", "running", "interrupted", "live"):
        task = tmp_path / state / "tasks" / "example"
        for name in (*names, "unrelated.json"):
            if state == "interrupted" and name == "record.json":
                continue
            path = task / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b" " * 70_000)
        if state != "live":
            (task / "replayed_requests.jsonl").touch()
    selected = set()
    def collect(root, journal, path, before):
        selected.add(path)
        return 0
    monkeypatch.setattr(compact, "compress_json", collect)
    compact.compact(tmp_path, {"running"})
    assert selected == {tmp_path / "closed" / "tasks" / "example" / name for name in names}


def test_linked_tapes_and_skip_remain_intact(tmp_path):
    data = tmp_path / "data"
    data.write_bytes(b"a" * 70_000)
    for name in ("soft", "hard", "running"):
        folder = tmp_path / name
        folder.mkdir()
        tape = folder / "provider_tape.jsonl"
        if name == "hard":
            os.link(data, tape)
        elif name == "soft":
            tape.symlink_to(data)
        else:
            tape.write_bytes(data.read_bytes())
    compact.compact(tmp_path, {"running"})
    assert len(list(tmp_path.rglob("provider_tape.jsonl"))) == 3
    assert not list(tmp_path.rglob("*.gz"))


def test_staging_requires_reserve(tmp_path, monkeypatch):
    tape = tmp_path / "provider_tape.jsonl"
    tape.write_bytes(b"x" * 70_000)
    usage = shutil.disk_usage(tmp_path)._replace(free=5_000_000_001)
    monkeypatch.setattr(compact.shutil, "disk_usage", lambda _: usage)
    with pytest.raises(OSError, match="reserve"):
        compact.compact(tmp_path, set())
    assert tape.exists()
    assert not list(tmp_path.rglob("*.gz"))


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS clone and transparent compression")
def test_csv_json_journal_precedes_replacement_and_shared_json_is_skipped(tmp_path, monkeypatch):
    payload = b"0\n" * 600_000
    for name in ("a.csv", "b.csv", "plain.json", "shared.json"):
        (tmp_path / name).write_bytes(payload)
    subprocess.run(["cp", "-c", tmp_path / "shared.json", tmp_path / "clone.json"], check=True)
    probe = tmp_path / "probe"
    subprocess.run(["ditto", "--hfsCompression", tmp_path / "plain.json", probe], check=True)
    supports_compression = bool(probe.stat().st_flags & stat.UF_COMPRESSED)
    collision = tmp_path / "b.csv.clone.tmp"
    collision.write_bytes(b"existing evidence")
    csv_target = tmp_path / "b.csv"
    created = csv_target.stat().st_birthtime
    metadata = compact.clone_metadata(csv_target)
    seen = []
    replace = os.replace

    def check_before_replace(source, target):
        assert read_records(tmp_path)[-1]["path"] == target.name
        seen.append(target.name)
        replace(source, target)

    monkeypatch.setattr(compact.os, "replace", check_before_replace)
    compact.compact(tmp_path, set())
    assert seen == (["b.csv", "plain.json"] if supports_compression else ["b.csv"])
    if not supports_compression:
        assert any(r["status"] == "verify_failed_or_uncompressed_kept" for r in read_records(tmp_path))
        assert (tmp_path / "plain.json").read_bytes() == payload
    assert collision.read_bytes() == b"existing evidence"
    assert csv_target.stat().st_birthtime == created
    assert compact.clone_metadata(csv_target) == metadata
    seen.clear()
    compact.compact(tmp_path, set())
    assert not seen


def test_concurrent_change_after_journal_keeps_both_versions(tmp_path, monkeypatch):
    tape = tmp_path / "provider_tape.jsonl"
    original = b"x" * 70_000
    tape.write_bytes(original)
    note = compact.note

    def change_source(journal, **record):
        note(journal, **record)
        if record.get("kind") == "tape":
            tape.write_bytes(b"new version")

    monkeypatch.setattr(compact, "note", change_source)
    with pytest.raises(RuntimeError, match="source changed"):
        compact.compact(tmp_path, set())
    assert tape.read_bytes() == b"new version"
    assert gzip.decompress(tape.with_suffix(".jsonl.gz").read_bytes()) == original


@pytest.mark.parametrize("link", [os.link, os.symlink])
def test_linked_journal_cannot_modify_other_file(tmp_path, link):
    other = tmp_path / "existing"
    other.write_bytes(b"stored evidence")
    journal = tmp_path / "compaction.jsonl"
    link(other, journal)
    with pytest.raises((OSError, ValueError)):
        compact.note(journal, kind="test")
    assert other.read_bytes() == b"stored evidence"


def test_failed_and_successful_rounds_journal_volume_free(tmp_path, monkeypatch):
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(compact.shutil, "disk_usage", lambda _: usage)
    result = compact.compact(tmp_path, set())
    assert result["volume_free_before"] == result["volume_free_after"] == usage.free
    (tmp_path / "provider_tape.jsonl").write_bytes(b"t" * 70_000)
    monkeypatch.setattr(compact, "compact_tape", lambda *args: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        compact.compact(tmp_path, set())
    last = read_records(tmp_path)[-1]
    assert last["status"] == "failed"
    assert last["volume_free_before"] == last["volume_free_after"] == usage.free


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS clone metadata")
def test_other_clone_group_and_distinct_metadata_are_preserved(tmp_path):
    content = b"csv\n" * 70_000
    master = tmp_path / "a.csv"
    master.write_bytes(content)
    target = tmp_path / "b.csv"
    target.write_bytes(content)
    subprocess.run(["cp", "-c", target, tmp_path / "sibling"], check=True)
    distinct = tmp_path / "c.csv"
    distinct.write_bytes(content)
    subprocess.run(["xattr", "-w", "test.owner", "attached to c", distinct], check=True)
    modes = tmp_path / "d.csv"
    modes.write_bytes(content)
    modes.chmod(0o400)
    assert stat.S_IMODE(modes.stat().st_mode) != stat.S_IMODE(master.stat().st_mode)
    previous = {p: p.stat().st_ino for p in (target, distinct, modes)}
    assert compact.compact(tmp_path, set())["csv_bytes_cloned"] == 0
    assert previous == {p: p.stat().st_ino for p in previous}
    assert subprocess.check_output(["xattr", "-p", "test.owner", distinct]).strip() == b"attached to c"


def test_a_second_compaction_of_the_same_root_waits_for_the_first(tmp_path):
    import threading
    import time

    import fcntl

    root = tmp_path / "round"
    root.mkdir()
    holder = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(holder, fcntl.LOCK_EX)
    finished = []
    worker = threading.Thread(target=lambda: finished.append(compact.compact(root, set())))
    worker.start()
    time.sleep(0.3)
    assert not finished
    fcntl.flock(holder, fcntl.LOCK_UN)
    os.close(holder)
    worker.join(10)
    assert finished and finished[0]["tape_bytes_saved"] == 0
