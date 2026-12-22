"""A client that reads a run's terminal manifest can start the next run at once.

The manifest turned terminal inside the run while its slot was released only after teardown, so a client polling
the manifest and submitting again got "A run is already in progress" (three full-suite runs on 2026-12-17 each
failed a different test this way)."""

from __future__ import annotations

import asyncio
import json

import pytest
from pathlib import Path

from fastapi.responses import StreamingResponse

from workbench.events import EventManager
from workbench.orchestrator._manifest import _write_manifest


def test_event_manager_rehydrates_durable_run_history_after_memory_reset(tmp_path: Path) -> None:
    from workbench.events import EventManager

    history_path = tmp_path / "runs" / "run-a" / "workflow_log.jsonl"
    first = EventManager()
    first.register_run("run-a", history_path)
    first.emit("run-a", {"event": "step_start", "step": "load", "message": "Loading"})
    first.emit("run-a", {"event": "step_complete", "step": "load", "message": "Loaded"})
    first.emit_terminal("run-a", "completed", "Workflow completed")

    second = EventManager()
    second.register_run("run-a", history_path)
    _queue, snapshot = second.subscribe("run-a")

    assert [event["event"] for event in snapshot] == [
        "step_start",
        "step_complete",
        "workflow_completed",
    ]


def test_sse_route_registers_completed_run_history_after_memory_reset(tmp_path: Path) -> None:
    from workbench.events import get_event_manager
    from workbench.http.runs_routes import run_events_endpoint
    from workbench.projects import create_project, create_run

    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    run_manifest = {
        "run_id": run.run_id,
        "mode": "auto",
        "status": "completed",
        "lineage": [],
    }
    (run.root / "run_manifest.json").write_text(
        json.dumps(run_manifest), encoding="utf-8"
    )
    history = [
        {"event": "step_start", "step": "load", "message": "Loading", "sequence": 0},
        {"event": "step_complete", "step": "load", "message": "Loaded", "sequence": 1},
        {"event": "workflow_completed", "step": None, "message": "Done", "status": "completed", "sequence": 2},
    ]
    (run.root / "workflow_log.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in history),
        encoding="utf-8",
    )

    events = get_event_manager()
    events._reset_for_testing()
    response = asyncio.run(
        run_events_endpoint(run.run_id, str(project.root))
    )

    assert isinstance(response, StreamingResponse)
    _queue, snapshot = events.subscribe(run.run_id)
    assert [event["event"] for event in snapshot] == [
        "step_start",
        "step_complete",
        "workflow_completed",
    ]


def _manager(monkeypatch):
    manager = EventManager(max_workers=1)
    monkeypatch.setattr("workbench.events._event_manager", manager)
    return manager


def test_a_terminal_manifest_frees_the_slot_before_teardown_ends(tmp_path, monkeypatch):
    manager = _manager(monkeypatch)
    assert manager.try_acquire_slot()
    (tmp_path / "raw_snapshot").mkdir()
    manager.register_run("first", tmp_path / "workflow_log.jsonl")
    manager.mark_active("first")
    _write_manifest(tmp_path, "first", "auto", "running", [], started_at="t", y="y", x=["x"])
    assert not manager.try_acquire_slot(), "a running run keeps its slot"
    _write_manifest(tmp_path, "first", "auto", "completed", [], started_at="t", y="y", x=["x"])
    assert manager.try_acquire_slot(), "a finished run's slot is free once its manifest says so"
    manager.mark_active("second")
    assert not manager.try_acquire_slot()
    manager.release_slot("first")
    assert not manager.try_acquire_slot(), "releasing the finished run does not free the second run's slot"
    manager.release_slot("second")
    assert manager.try_acquire_slot()


def test_project_scoped_history_never_crosses_same_named_runs(tmp_path, monkeypatch):
    from workbench.http.runs_routes import run_events_endpoint
    from workbench.projects import create_project

    _manager(monkeypatch)
    roots = [create_project(tmp_path, name).root for name in ("first", "second")]
    for root in roots:
        folder = root / "runs/copied"
        folder.mkdir()
        _write_manifest(folder, "copied", "auto", "completed", [], started_at="t", y="y", x=[])
        entry = {"event": "workflow_completed", "status": "completed", "message": root.name}
        (folder / "workflow_log.jsonl").write_text(json.dumps(entry) + "\n")

    async def follow():
        responses = [await run_events_endpoint("copied", str(root)) for root in roots]
        for root, response in zip(roots, responses, strict=True):
            [event] = [item async for item in response.body_iterator]
            assert json.loads(event.split("data: ")[1])["message"] == root.name, "Scope event replays to their owning run directory"

    asyncio.run(follow())


def test_colliding_run_ids_never_cancel_the_other_project(tmp_path, monkeypatch):
    from workbench.http.runs_routes import cancel_run_endpoint
    from workbench.projects import create_project

    manager = _manager(monkeypatch)
    first, other = [create_project(tmp_path, name).root / "runs/same" for name in ("first", "other")]
    for path in [first, other]:
        (path / "raw_snapshot").mkdir(parents=True)
        _write_manifest(path, path.name, "auto", "running", [], started_at="t", y="y", x=[])
    assert manager.try_acquire_slot()
    manager.register_run(first.name, first / "workflow_log.jsonl")
    manager.mark_active(first.name)
    try:
        result = cancel_run_endpoint(other.name, str(other.parent.parent))
        assert result["status"] == "interrupted", "Resolve the physical project before attributing a live worker"
        assert not manager.is_cancel_requested(first.name)
        assert not (first / "workflow_log.jsonl").exists()
    finally:
        manager.release_slot(first.name)


def test_append_failure_does_not_publish_or_advance_a_sequence(tmp_path, monkeypatch):
    import workbench.events as events

    manager = _manager(monkeypatch)
    path = tmp_path / "runs/r/workflow_log.jsonl"
    manager.register_run("r", path)
    subscriber, _ = manager.subscribe("r")
    with monkeypatch.context() as patch:
        patch.setattr(events, "_append_history", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError):
            manager.emit("r", {"message": "unsaved"})
    assert subscriber.empty()
    manager.emit("r", {"run_id": "foreign", "sequence": 44, "message": "committed"})
    manager.emit_terminal("r", "completed", "done")
    manager.emit_terminal("r", "failed", "too late")
    manager.emit("r", {"event": "step_start"})
    durable = [json.loads(line) for line in path.read_text().splitlines()]
    assert [e["sequence"] for e in durable] == [0, 1], "Publish a sequence only after append succeeds and seal the first terminal"
    assert [e["run_id"] for e in durable] == ["r", "r"]
    assert [subscriber.get_nowait() for _ in range(3)] == [*durable, None]
    assert subscriber.empty()


@pytest.mark.parametrize("status", ["partial", "cancelled", "completed"])
def test_terminal_manifest_finishes_an_incomplete_stream(tmp_path, monkeypatch, status):
    from workbench.http.runs_routes import run_events_endpoint
    from workbench.projects import create_project, create_run

    _manager(monkeypatch)
    root = create_project(tmp_path, "demo").root
    run = create_run(root, mode="auto")
    _write_manifest(run.root, run.run_id, "auto", status, [], started_at="t", y="y", x=[])

    async def follow():
        response = await run_events_endpoint(run.run_id, str(root))
        return [event async for event in response.body_iterator]

    frames = asyncio.run(asyncio.wait_for(follow(), 2))
    assert len(frames) == 1 and frames[0].startswith(f"event: workflow_{status}\n")


def test_visible_cancel_applies_once_after_uncertain_sync(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from workbench import events

    manager = _manager(monkeypatch)
    folder = tmp_path / "runs/r"
    (folder / "raw_snapshot").mkdir(parents=True)
    path = folder / "workflow_log.jsonl"
    key = manager.register_run("r", path)
    writer = events.jsonl_writer

    @contextmanager
    def uncertain(*args, **kwargs):
        with writer(*args, **kwargs) as publish:
            def write(event):
                publish(event)
                raise events.JournalPublishedError("fsync failed")
            yield write

    manager.mark_active(key)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(events, "jsonl_writer", uncertain)
            with pytest.raises(events.JournalPublishedError):
                manager.request_cancel(key)
        assert manager.is_cancel_requested(key), "Honor a visible cancellation even if durability could not be confirmed"
        assert manager.request_cancel(key)
        assert len(path.read_text().splitlines()) == 1
    finally:
        manager.release_slot(key)


@pytest.mark.parametrize("bad", [
    {"sequence": 0}, {"sequence": False}, {"run_id": "another"}, {"event": "step_start\ndata"},
    {"event": "workflow_completed", "status": "failed"}, {"event": "workflow_unknown"},
])
def test_refresh_checks_the_whole_extension_before_publishing(tmp_path, bad):
    path = tmp_path / "workflow_log.jsonl"
    manager = EventManager()
    key = manager.register_run("r", path)
    subscriber, _ = manager.subscribe(key)
    first = '{"event":"step_start","sequence":0}\n'
    path.write_text(first + json.dumps({"event": "step_complete", **bad}) + "\n")
    with pytest.raises(ValueError):
        manager.refresh(key)
    assert subscriber.empty(), "Validate the whole appended segment before updating the cursor or queue"
    path.write_text(first)
    manager.refresh(key)
    assert subscriber.get_nowait() == json.loads(first) and subscriber.empty()


@pytest.mark.parametrize("tail", [b'{"step":', b'{"sequence":0,"sequence":1}', b'invalid', b'\xf0\x9f'])
def test_damaged_progress_never_changes_complete_history(tmp_path, tail):
    path = tmp_path / "workflow_log.jsonl"
    content = b'{"event":"step_start","sequence":0}\n' + tail
    path.write_bytes(content)
    manager = EventManager()
    key = manager.register_run("r", path)
    with pytest.raises(ValueError):
        manager.emit_terminal(key, "completed", "unverified")
    assert path.read_bytes() == content


def test_durable_terminal_stops_reentry_even_without_a_final_event(tmp_path):
    from workbench.services.pinned_run_directory import claim_run
    import os

    folder = tmp_path / "runs/r"
    (folder / "raw_snapshot").mkdir(parents=True)
    _write_manifest(folder, "r", "auto", "completed", [], started_at="t", y="y", x=[])
    events = EventManager()
    key = events.register_run("r", folder / "workflow_log.jsonl")
    with pytest.raises(ValueError):
        events.mark_active(key)
    os.close(claim_run(folder))


def test_reopen_preserves_the_exact_prefix_and_refuses_duplicate_work(tmp_path):
    root = tmp_path / "runs/r"
    (root / "raw_snapshot").mkdir(parents=True)
    path = root / "workflow_log.jsonl"
    prefix = b'{"event":"step_start", "sequence":0}'
    path.write_bytes(prefix)
    inode = path.stat().st_ino
    writer, reopened = EventManager(), EventManager()
    key = writer.register_run("r", path)
    for number in range(256):
        writer.emit(key, {"event": "step_complete", "message": str(number)})
    writer.emit_terminal(key, "completed", "saved")
    with pytest.raises(ValueError):
        reopened.mark_active(key)
    reopened.emit_terminal(key, "failed", "stale")
    _, snapshot = reopened.subscribe(key)
    assert path.stat().st_ino == inode and path.read_bytes().startswith(prefix + b"\n")
    assert [row["sequence"] for row in snapshot] == list(range(258))
    assert snapshot[-1]["status"] == "completed"


def test_concurrent_append_during_replay_keeps_one_ordered_history(tmp_path, monkeypatch):
    from workbench import events

    path = tmp_path / "runs/r/workflow_log.jsonl"
    writer, reader = EventManager(), EventManager()
    key = writer.register_run("r", path)
    writer.emit(key, {"event": "step_start"})
    parse = events.parse_jsonl

    def progress(raw, **kwargs):
        monkeypatch.setattr(events, "parse_jsonl", parse)
        writer.emit(key, {"event": "step_complete"})
        return parse(raw, **kwargs)

    monkeypatch.setattr(events, "parse_jsonl", progress)
    subscriber, snapshot = reader.subscribe(key)
    writer.emit_terminal(key, "completed", "done")
    reader.refresh(key)
    all_events = snapshot + list(iter(subscriber.get_nowait, None))
    assert [e["sequence"] for e in all_events] == [0, 1, 2]
    assert len(path.read_text().splitlines()) == 3


@pytest.mark.parametrize("kind", ["missing", "file", "link", "private"])
def test_unverifiable_owner_never_rewrites_a_run(tmp_path, monkeypatch, kind):
    from workbench.services.run_lifecycle import observed_manifest
    from workbench.http.runs_routes import list_runs_endpoint
    from workbench.projects import create_project

    _manager(monkeypatch)
    root = create_project(tmp_path, "demo").root
    folder = root / "runs/old"
    folder.mkdir()
    snapshot = folder / "raw_snapshot"
    if kind == "file":
        snapshot.write_bytes(b"old")
    elif kind == "link":
        snapshot.symlink_to(root)
    elif kind == "private":
        snapshot.mkdir()
    model = "linear_mixed_effects" if kind == "private" else "ols"
    _write_manifest(folder, "old", "auto", "running", [], started_at="t", y="y", x=[], requested_model_type=model)
    path = folder / "run_manifest.json"
    before = path.read_bytes()
    assert observed_manifest(folder)["status"] == "PERSISTENCE_INCOMPLETE"
    assert list_runs_endpoint(str(root))["runs"][0]["status"] == "PERSISTENCE_INCOMPLETE"
    assert path.read_bytes() == before and not (folder / "errors.json").exists()


@pytest.mark.parametrize("alias", [".", "sibling/../real", "real/", "other"])
def test_run_ownership_rejects_redirects_and_aliases(tmp_path, alias):
    from workbench.repository.run_repository import _resolve_run_root
    from workbench.api_errors import WorkbenchAPIError

    real = tmp_path / "runs/real"
    real.mkdir(parents=True)
    (real.parent / "other").symlink_to(real)
    with pytest.raises(WorkbenchAPIError, match="run_id"):
        _resolve_run_root(str(tmp_path), alias)


def test_failure_to_persist_a_terminal_manifest_keeps_the_slot(tmp_path, monkeypatch):
    manager = _manager(monkeypatch)
    assert manager.try_acquire_slot()
    (tmp_path / "raw_snapshot").mkdir()
    manager.register_run("first", tmp_path / "workflow_log.jsonl")
    manager.mark_active("first")
    with monkeypatch.context() as patch:
        patch.setattr("workbench.orchestrator._manifest.write_json", lambda *_: (_ for _ in ()).throw(OSError("full")))
        with pytest.raises(OSError):
            _write_manifest(tmp_path, "first", "auto", "completed", [], started_at="t", y="y", x=[])
    assert not manager.try_acquire_slot(), "Do not release the active writer on a failed terminal publication"
    manager.release_slot("unknown")
    assert not manager.try_acquire_slot()
    manager.release_slot("first")


def test_only_an_active_run_can_be_marked_finished(monkeypatch):
    manager = _manager(monkeypatch)
    assert manager.try_acquire_slot()
    manager.mark_finished("never-active")
    assert not manager.try_acquire_slot()
