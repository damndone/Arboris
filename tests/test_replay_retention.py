import hashlib
import json
import os
import sys

import pytest

from agent_eval import compact_rounds as compact
from agent_eval import replay_retention as retention


def make_inputs(out, task, data=b"id,value\n1,2\n"):
    folder = out / "qrdata40" / "ask" / task
    run = folder / "tasks" / f"{task}.r1"
    project = run / "project"
    upload = project / "data" / "uploads" / hashlib.sha256(data).hexdigest()
    snapshot = project / "runs" / "run-id" / "raw_snapshot" / "small.bin"
    csv = run / "small.csv"
    for path in (upload, snapshot, csv):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (run / "record.json").write_text("{}")
    return folder, (upload, snapshot, csv)


def journal_entries(folder):
    return [json.loads(line) for line in next(folder.glob("compaction-*.jsonl")).read_text().splitlines()]


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS clones")
def test_closed_inputs_share_one_group_across_replays_and_remain_independently_writable(tmp_path):
    prior = tmp_path / "prior"
    out = tmp_path / "current"
    previous, originals = make_inputs(prior, "old")
    (prior / "replay_report.json").write_text('{"tasks": [{"task": "old"}]}')
    first, copies = make_inputs(out, "first")
    second, more = make_inputs(out, "second")
    saved = {path: (path.stat().st_mtime_ns, path.stat().st_birthtime, compact.clone_metadata(path))
             for path in copies + more}
    index = retention.ReplayInputs(out)
    for folder in (first, second):
        result = retention.share_closed_inputs(folder, index)
        assert result["cloned"] == 3, "share small CSV, raw snapshots and hash-addressed uploads with closed projects"
        assert len([row for row in journal_entries(folder) if row["status"] == "verified_before_replace"]) == 3
    assert not retention.share_closed_inputs(first, index)["cloned"]
    group, = {compact.apfs_clone_info(path)[0] for path in copies + more}
    assert group and group in {compact.apfs_clone_info(path)[0] for path in originals}
    assert not list(previous.glob("compaction-*"))
    assert saved == {path: (path.stat().st_mtime_ns, path.stat().st_birthtime, compact.clone_metadata(path))
                     for path in copies + more}
    assert len({path.stat().st_ino for path in copies + more}) == 6
    copies[0].write_bytes(b"new")
    assert all(path.read_bytes() == b"id,value\n1,2\n" for path in copies[1:] + more + originals)


def test_unavailable_cloning_is_reported_and_never_falls_back_to_links(tmp_path, monkeypatch):
    out = tmp_path / "out"
    folder, files = make_inputs(out, "closed")
    monkeypatch.setattr(compact, "apfs_clone_info", lambda _: None)
    before = [path.stat().st_ino for path in files]
    result = retention.share_closed_inputs(folder, retention.ReplayInputs(out))
    assert result["unavailable"] == 3 and result["cloned"] == 0
    assert [path.stat().st_ino for path in files] == before
    assert journal_entries(folder)[-1]["unavailable"] == 3


def test_inactive_scope_does_not_include_running_tasks_links_or_unrelated_blobs(tmp_path, monkeypatch):
    out = tmp_path / "out"
    folder, files = make_inputs(out, "closed")
    active, _ = make_inputs(out, "running")
    unrelated = files[0].with_name("unrelated")
    unrelated.write_bytes(b"unrelated")
    (folder / "alias").symlink_to(active)
    files[1].with_name("link.csv").symlink_to(unrelated)
    os.link(unrelated, files[1].with_name("hard.csv"))
    observed = []
    monkeypatch.setattr(compact, "apfs_clone_info", lambda path: observed.append(path))
    retention.share_closed_inputs(folder, retention.ReplayInputs(out))
    assert set(observed) == set(files)


def test_misnamed_upload_fails_with_originals_and_failure_journal_intact(tmp_path):
    out = tmp_path / "out"
    folder, files = make_inputs(out, "closed")
    files[0].write_bytes(b"tampered")
    with pytest.raises(ValueError, match="upload"):
        retention.share_closed_inputs(folder, retention.ReplayInputs(out))
    assert files[0].read_bytes() == b"tampered"
    assert journal_entries(folder)[-1]["status"] == "failed"


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS clones")
@pytest.mark.parametrize("changed", ["source", "target", "stage"])
def test_identity_change_after_journaling_prevents_replacement(tmp_path, monkeypatch, changed):
    out = tmp_path / "out"
    folder, files = make_inputs(out, "closed")
    note = compact.note

    def change(journal, **row):
        note(journal, **row)
        if row["status"] == "verified_before_replace":
            if changed == "source":
                path = out.parent / row["clone_of"]
            elif changed == "target":
                path = folder / row["path"]
            else:
                path = next(folder.rglob(".compact-*/clone"))
            path.write_bytes(b"modified")

    monkeypatch.setattr(compact, "note", change)
    original_inodes = [path.stat().st_ino for path in files]
    with pytest.raises(RuntimeError, match="source changed"):
        retention.share_closed_inputs(folder, retention.ReplayInputs(out))
    assert original_inodes == [path.stat().st_ino for path in files]
    assert journal_entries(folder)[-1]["status"] == "failed"


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS clones")
def test_concurrent_workers_publish_only_their_own_closed_inputs(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    out = tmp_path / "out"
    projects = [make_inputs(out, name) for name in ("first", "second", "third")]
    index = retention.ReplayInputs(out)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda pair: retention.share_closed_inputs(pair[0], index), projects))
    assert index.totals["masters"] == 1 and index.totals["cloned"] == 8
    group, = {compact.apfs_clone_info(path)[0] for _, files in projects for path in files}
    assert group


def test_closed_failed_task_reports_nonzero_exit_and_finishes_retention(tmp_path, monkeypatch):
    from agent_eval import replay_round
    import subprocess

    out = tmp_path / "out"
    folder, _ = make_inputs(out, "failed")
    monkeypatch.setattr(compact, "apfs_clone_info", lambda _: None)
    monkeypatch.setattr(replay_round.subprocess, "run",
                        lambda command, **kwargs: subprocess.CompletedProcess(command, 11))
    assert replay_round._replay_one("failed", tmp_path / "in", out, []) == ("failed", 11)
    assert [row["kind"] for row in journal_entries(folder) if row["status"] == "finished"] == ["inputs", "round"]


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS clones")
def test_reuse_dataset_already_cloned_by_the_launcher_instead_of_creating_another_group(tmp_path):
    import subprocess

    prior = tmp_path / "prior"
    make_inputs(prior, "old")
    (prior / "replay_report.json").write_text('{"tasks": [{"task": "old"}]}')
    out = tmp_path / "current"
    folder, (upload, raw, csv) = make_inputs(out, "current")
    source = tmp_path / "fixture"
    csv.rename(source)
    subprocess.run(["cp", "-c", source, csv], check=True)
    result = retention.share_closed_inputs(folder, retention.ReplayInputs(out))
    assert result["cloned"] == 2
    group, = {compact.apfs_clone_info(path)[0] for path in (upload, raw, csv, source)}
    assert group


def test_launcher_creates_an_independent_private_fixture(tmp_path):
    from agent_eval_run import _place_dataset

    source, target = tmp_path / "public.csv", tmp_path / "placed.csv"
    source.write_bytes(b"name\na\n")
    source.chmod(0o644)
    _place_dataset(source, target)
    assert target.read_bytes() == source.read_bytes()
    assert target.stat().st_mode & 0o777 == 0o600
    assert source.stat().st_mode & 0o777 == 0o644
    target.write_bytes(b"changed")
    assert source.read_bytes() == b"name\na\n"


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS clones")
def test_same_size_different_content_and_unsafe_metadata_are_kept(tmp_path):
    import subprocess

    out = tmp_path / "current"
    folder, (upload, raw, csv) = make_inputs(out, "current")
    csv.write_bytes(b"x" * csv.stat().st_size)
    subprocess.run(["xattr", "-w", "test.owner", "evidence", raw], check=True)
    before = [path.stat().st_ino for path in (upload, raw, csv)]
    result = retention.share_closed_inputs(folder, retention.ReplayInputs(out))
    assert before == [path.stat().st_ino for path in (upload, raw, csv)]
    assert result["skipped"] == 1 and result["cloned"] == 0


def test_prior_reports_index_only_eligible_uploads_beyond_the_latest_round(tmp_path, monkeypatch):
    old, latest, out = (tmp_path / name for name in ("old", "latest", "out"))
    closed, (upload, raw, outer) = make_inputs(old, "closed")
    running, _ = make_inputs(old, "active")
    link, (redirect, *_) = make_inputs(old, "linked")
    redirect.parent.rename(link / "outside")
    redirect.parent.symlink_to(upload.parent, target_is_directory=True)
    report = old / "replay_report.json"
    report.write_text('{"tasks":[{"task":"closed"},{"task":"active"},{"task":"linked"}]}')
    (running / "run.log").write_text("resumed")
    os.utime(report, (10, 10))
    make_inputs(latest, "another", b"id,value\n3,4\n")
    (latest / "replay_report.json").write_text('{"tasks":[{"task":"another"}]}')
    entries = list(retention._previous_inputs(out))
    assert [p for p, _, _ in entries if p.is_relative_to(old)] == [upload]
    assert all(p not in {raw, outer} for p, _, _ in entries)
    monkeypatch.setattr(retention, "MAX_PRIOR_INPUTS", 1)
    assert sum(map(len, retention.ReplayInputs(out).previous.values())) == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS clones")
def test_nonadjacent_closed_upload_is_cloned_without_mutating_its_source(tmp_path):
    old, latest, out = (tmp_path / name for name in ("old", "latest", "out"))
    _, (original, *_) = make_inputs(old, "earlier")
    before = compact.identity(compact.snapshot(original))
    report = old / "replay_report.json"
    report.write_text('{"tasks":[{"task":"earlier"}]}')
    os.utime(report, (10, 10))
    make_inputs(latest, "another", b"id,value\n3,4\n")
    (latest / "replay_report.json").write_text('{"tasks":[{"task":"another"}]}')
    folder, files = make_inputs(out, "again")
    status = retention.share_closed_inputs(folder, retention.ReplayInputs(out))
    assert status["cloned"] == 3
    assert len({compact.apfs_clone_info(p)[0] for p in [original, *files]}) == 1
    assert before == compact.identity(compact.snapshot(original))
    files[0].write_bytes(b"edited")
    assert original.read_bytes() == files[1].read_bytes() == b"id,value\n1,2\n"


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS clones")
def test_unsafe_prior_metadata_does_not_block_same_round_sharing(tmp_path):
    import subprocess

    prior, out = tmp_path / "prior", tmp_path / "out"
    _, (upload, *_) = make_inputs(prior, "earlier")
    subprocess.run(["xattr", "-w", "test.owner", "history", upload], check=True)
    (prior / "replay_report.json").write_text('{"tasks":[{"task":"earlier"}]}')
    folder, copies = make_inputs(out, "next")
    result = retention.share_closed_inputs(folder, retention.ReplayInputs(out))
    assert result["skipped"] == 1 and result["cloned"] == 2
    assert len({compact.apfs_clone_info(p)[0] for p in copies}) == 1
    assert compact.clone_metadata(upload) is None
    assert all(compact.clone_metadata(p) is not None for p in copies)


def _panel(root, when):
    rows = []
    for name in retention.QR_CERTIFIED:
        folder, _ = make_inputs(root, name)
        record = folder / "tasks" / f"{name}.r1" / "record.json"
        record.write_text(json.dumps(dict(task_id=name, source="qrdata", suite="external",
                                          status="ran", replay_of="prior", replay={})))
        rows.append(dict(task=name, status="ran"))
    report = root / "replay_report.json"
    report.write_text(json.dumps(dict(tasks=rows)))
    stamp = report.stat().st_mtime + when
    os.utime(report, (stamp, stamp))
    return report


def test_rotate_preserves_registry_baseline_and_recent_then_restores(tmp_path):
    import archive_store
    from agent_eval.round_registry import has_result

    local = tmp_path / "local"
    reports = [_panel(local / "agent-eval" / str(i), i) for i in range(5)]
    pinned = reports[2].parent
    (pinned / "KEEP").touch()
    old = reports[1].parent
    payload = old / "qrdata40"
    before = {p.relative_to(payload): compact.digest(p) for p in payload.rglob("*") if p.is_file()}
    assert retention.rotate(local) == {"candidates": 1}
    assert retention.rotate(local, apply=True)["archived"] == 1
    assert all((p.parent / "qrdata40").is_dir() == (p.parent != old) and p.is_file() for p in reports)
    assert not retention.rotate(local, apply=True)
    assert has_result(tmp_path, {"out": str(payload / "ask" / retention.QR_CERTIFIED[0])})
    sha = json.loads((old / "replay-archive.json").read_bytes())["sha256"]
    target = tmp_path / "restored"
    archive_store.restore(sha, target, local)
    assert before == {p.relative_to(target): compact.digest(p) for p in target.rglob("*") if p.is_file()}


def test_changed_failed_partial_and_live_inputs_stay_hot(tmp_path):
    root = tmp_path / "agent-eval" / "closed"
    report = _panel(root, 1)
    tasks = retention._closed_panel(report, tmp_path)
    assert tasks
    data = json.loads(report.read_bytes())
    for extra in (dict(tasks_failed=["interrupted"]), dict(transport_failures=["failed"]), dict(tasks=data["tasks"][:-1])):
        report.write_text(json.dumps({**data, **extra}))
        assert not retention._closed_panel(report, tmp_path)
    report.write_text(json.dumps(data))
    provider = root / "qrdata40" / "ask" / retention.QR_CERTIFIED[0] / "provider_tape.jsonl"
    provider.write_bytes(b"unique")
    assert retention._archive(report, tmp_path, tasks) is None
    assert provider.read_bytes() == b"unique"
    provider.unlink()
    provider.symlink_to(report)
    assert retention._archive(report, tmp_path, tasks) is None
    assert provider.is_symlink()
    assert not (root / "replay-archive.json").exists()


def test_focused_dev_replay_requires_unchanged_result(tmp_path):
    name = retention.DEV18[0]
    root = tmp_path / "agent-eval" / "dev"
    make_inputs(root, name)
    report = root / "replay_report.json"
    data = dict(tasks=[dict(task=name, status="ran")])
    for changed in (0, 1):
        report.write_text(json.dumps(dict(data, tasks_diverged=changed)))
        assert bool(retention._closed_panel(report, tmp_path)) == (not changed)


def test_partially_written_report_does_not_block_other_rounds(tmp_path):
    root = tmp_path / "agent-eval" / "active"
    root.mkdir(parents=True)
    report = root / "replay_report.json"
    report.write_text('{"tasks":')
    assert retention.rotate(tmp_path, apply=True) == {"unreadable_kept": 1}
    assert report.read_text() == '{"tasks":'
