from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from workbench.artifacts import read_json
from workbench.app import app
from workbench.events import get_event_manager
from workbench.orchestrator import _lineage, _write_manifest
from workbench.projects import create_project, create_run


def test_background_run_cancel_checkpoint_terminalises_as_interrupted(tmp_path: Path, monkeypatch) -> None:
    import workbench.services.run_service as service

    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    upload = run.root / "input.csv"
    upload.write_text("y,x\n1,1\n", encoding="utf-8")
    _write_manifest(
        run.root,
        run.run_id,
        "auto",
        "running",
        _lineage([upload]),
        started_at=datetime.now(timezone.utc).isoformat(),
        y="y",
        x=["x"],
    )
    events = get_event_manager()
    assert events.try_acquire_slot()
    events.register_run(run.run_id, run.root / "workflow_log.jsonl")
    events.mark_active(run.run_id)
    assert events.request_cancel(run.run_id)

    def fake_workflow(*args, **kwargs):
        from workbench.engine.context import RunInterruptionRequested

        raise RunInterruptionRequested(kwargs["stop_reason"]() or "cancelled")

    monkeypatch.setattr(service, "_run_workflow", fake_workflow)
    service._bg_run(
        run.root,
        run.run_id,
        upload,
        "auto",
        "y",
        ["x"],
        datetime.now(timezone.utc).isoformat(),
        model_type="ols",
    )

    manifest = read_json(run.root / "run_manifest.json")
    assert manifest["status"] == "interrupted"
    issue = read_json(run.root / "errors.json")["issues"][0]
    assert issue["code"] == "WORKFLOW_CANCELLED"
    assert not events.is_active(run.run_id)


def test_direct_worker_cannot_be_interrupted_by_an_independent_observer(tmp_path):
    from workbench.orchestrator import run_workflow
    from workbench.services.run_lifecycle import observed_manifest

    root = create_project(tmp_path, "demo").root
    statuses = []

    def observe(*_):
        run, = (root / "runs").iterdir()
        statuses.append(observed_manifest(run)["status"])

    result = run_workflow(root, [Path(__file__).parent / "fixtures/forest_min.csv"], mode="auto",
                          y="wage", x=["education", "experience"], model_type="ols", on_step=observe)
    assert result["status"] == "completed"
    assert set(statuses) == {"running"}, "Every synchronous workflow must hold the same ownership lock as a background worker"
    assert not read_json(root / "runs" / result["run_id"] / "errors.json")["issues"]


def test_worker_keeps_its_project_when_an_alias_moves_before_dispatch(tmp_path, monkeypatch):
    from workbench.events import EventManager
    from workbench.services.run_service import _submit_run

    owner, other = [create_project(tmp_path, name).root for name in ["one", "two"]]
    alias = tmp_path / "current"
    alias.symlink_to(owner)
    events = EventManager()
    monkeypatch.setattr("workbench.events._event_manager", events)

    def redirect(run_id):
        moved = tmp_path / "moved"
        moved.symlink_to(other)
        moved.replace(alias)

    assert events.try_acquire_slot()
    result = _submit_run(alias, form={"y": "wage", "x": "education,experience", "model_type": "ols"},
        upload_file=Path(__file__).parent / "fixtures/forest_min.csv", upload_filename="sample.csv",
        started_at=datetime.now(timezone.utc).isoformat(), before_dispatch=redirect)
    events.executor.shutdown(wait=True)
    assert events.try_acquire_slot(), "Close the original lease even if a project alias changes"
    assert not list((other / "runs").iterdir())
    assert read_json(owner / "runs" / result["run_id"] / "run_manifest.json")["status"] == "completed"


def test_recovery_rereads_the_manifest_before_interrupting_a_stale_snapshot(tmp_path):
    from workbench.services.run_lifecycle import reconcile_run

    run = create_run(create_project(tmp_path, "demo").root, mode="auto")
    _write_manifest(run.root, run.run_id, "auto", "running", [], started_at="t", y="y", x=[])
    path = run.root / "run_manifest.json"
    stale = read_json(path)
    _write_manifest(run.root, run.run_id, "auto", "completed", [], started_at="t", y="y", x=[])
    errors = run.root / "errors.json"
    before = path.read_bytes(), errors.read_bytes()
    stale = reconcile_run(run.root, stale)
    assert stale["status"] == "completed" and (path.read_bytes(), errors.read_bytes()) == before


@pytest.mark.parametrize("phase", ["before", "submit", "config", "notify"])
def test_worker_ownership_survives_dispatch_and_notification_failures(tmp_path, monkeypatch, phase):
    from workbench.services import run_service as service
    from workbench.events import EventManager

    root = create_project(tmp_path, "demo").root
    events = EventManager()
    monkeypatch.setattr("workbench.events._event_manager", events)

    def fail(*args, **kwargs):
        raise OSError(phase)

    def prepared(run_id):
        if phase != "before":
            return
        path = root / "runs" / run_id
        observed = service.observed_manifest(path)
        assert observed["status"] == "running", "Acquire ownership before exposing the running manifest"
        fail()

    def submit():
        return service._submit_run(root, form={"y": "wage", "x": "education,experience", "model_type": "ols"},
            upload_file=Path(__file__).parent / "fixtures/forest_min.csv", upload_filename="sample.csv",
            started_at=datetime.now(timezone.utc).isoformat(), before_dispatch=prepared)

    if phase == "submit":
        monkeypatch.setattr(events.executor, "submit", fail)
    if phase == "config":
        monkeypatch.setattr(service, "load_config", fail)
    if phase == "notify":
        monkeypatch.setattr(events, "emit_terminal", fail)
    assert events.try_acquire_slot()
    if phase in {"before", "submit"}:
        with pytest.raises(OSError, match=phase):
            submit()
        events.release_slot(None)
    else:
        submit()
    events.executor.shutdown(wait=True)
    manifest, = root.glob("runs/*/run_manifest.json")
    assert not events.is_active(manifest.parent.name)
    assert read_json(manifest)["status"] == {"config": "failed", "notify": "completed"}.get(phase, "interrupted")
    assert events.try_acquire_slot(), "Every worker exit must return its reservation"


def test_cancel_endpoint_requests_cooperative_stop_for_active_run(tmp_path: Path) -> None:
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    upload = run.root / "input.csv"
    upload.write_text("y,x\n1,1\n", encoding="utf-8")
    _write_manifest(
        run.root,
        run.run_id,
        "auto",
        "running",
        _lineage([upload]),
        started_at=datetime.now(timezone.utc).isoformat(),
        y="y",
        x=["x"],
    )
    events = get_event_manager()
    assert events.try_acquire_slot()
    events.register_run(run.run_id, run.root / "workflow_log.jsonl")
    events.mark_active(run.run_id)
    try:
        response = TestClient(app).post(
            f"/runs/{run.run_id}/cancel",
            params={"project_root": str(project.root)},
        )
        assert response.status_code == 200
        assert response.json() == {"run_id": run.run_id, "status": "cancelling"}
        assert events.is_cancel_requested(run.run_id)
    finally:
        events.release_slot(run.run_id)
