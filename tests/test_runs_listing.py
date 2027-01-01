from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from workbench.app import app
from workbench.orchestrator import _lineage, _write_manifest
from workbench.projects import create_project, create_run


def test_run_list_reconciles_a_dead_running_manifest(tmp_path: Path) -> None:
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    _write_manifest(
        run.root,
        run.run_id,
        "auto",
        "running",
        _lineage([tmp_path / "data.csv"]),
        started_at=datetime.now(timezone.utc).isoformat(),
        y="y",
        x=["x"],
    )

    response = TestClient(app).get(
        "/runs",
        params={"project_root": str(project.root)},
    )

    assert response.status_code == 200
    listed = next(item for item in response.json()["runs"] if item["run_id"] == run.run_id)
    assert listed["status"] == "interrupted"


def test_list_and_detail_expose_only_declared_roles_without_redefining_x(tmp_path: Path):
    project = create_project(tmp_path, "roles")
    client = TestClient(app)
    params = {"project_root": str(project.root)}
    cases = [
        ({"iv_endog": '["years, school","ability"]', "iv_instruments": '["distance"]'}, [], ["years, school", "ability"]),
        ({"focal_x": ["b", "a", "b"]}, ["a", "b"], []),
        ({"focal_x": "b", "iv_endog": ["education"]}, ["b"], ["education"]),
        ({"iv_endog": [None], "focal_x": "missing"}, [], []),
        ({}, [], []),
    ]
    for form, focus, endogenous in cases:
        run = create_run(project.root, mode="auto")
        _write_manifest(run.root, run.run_id, "auto", "completed", _lineage([tmp_path / "data.csv"]),
                        started_at=datetime.now(timezone.utc).isoformat(), y="outcome", x=["a", "b"])
        path = run.root / "run_inputs.json"
        if form:
            path.write_text(json.dumps({"form": form}))
        listed = next(row for row in client.get("/runs", params=params).json()["runs"] if row["run_id"] == run.run_id)
        detail = client.get(f"/runs/{run.run_id}", params=params)
        assert detail.status_code == 200, detail.text
        for row in listed, detail.json():
            assert row["x"] == ["a", "b"]
            assert row.get("iv_endog", []) == endogenous
            assert row.get("focal_x", []) == focus
            assert "iv_instruments" not in row
