from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from tests.operation_request_fixtures import post_project, post_csv_run
from workbench.api import app
from workbench.events import get_event_manager


def test_bad_survey_columns_are_rejected_before_creating_a_running_manifest(tmp_path):
    client = TestClient(app)
    root = Path(post_project(client, tmp_path, "demo").json()["project_root"])
    form = dict(project_root=str(root), y="y", x="x", survey_replicate_weights="[1]")
    events = get_event_manager()
    try:
        response = post_csv_run(client, form, "data.csv", b"y,x\n1,1\n")
        assert response.status_code == 422
        assert not list(root.glob("runs/*/run_manifest.json")), "Decode all column selectors before reserving a run identity"
    finally:
        events._reset_for_testing()


def test_post_runs_parses_imputation_json_and_passes_to_background_worker(
    tmp_path: Path,
    monkeypatch,
):
    client = TestClient(app)
    project_response = post_project(client, tmp_path, "demo")
    project_root = project_response.json()["project_root"]
    source = tmp_path / "data.csv"
    pd.DataFrame({"y": [1 + 2 * i for i in range(35)], "x": list(range(35))}).to_csv(
        source,
        index=False,
    )

    captured: dict[str, object] = {}

    def fake_submit(fn, *args, **options):
        captured["fn"] = fn
        captured["options"] = options
        get_event_manager().release_slot(args[1])

    monkeypatch.setattr(get_event_manager().executor, "submit", fake_submit)

    with source.open("rb") as handle:
        response = post_csv_run(client, {
            "project_root": project_root,
            "mode": "auto",
            "y": "y",
            "x": "x",
            "imputation": json.dumps({"method": "mice"}),
        }, "data.csv", handle)

    assert response.status_code == 200
    assert response.json()["status"] == "running"
    assert captured["options"]["imputation"] == {"method": "mice"}
