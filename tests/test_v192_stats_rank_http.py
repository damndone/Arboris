"""Manual HTTP preview, confirmation, durable version selection and fresh execution."""
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from tests.test_data_column_cast import _source_project
from workbench.app import app


def test_manual_rank_request_persists_version_and_reexecutes_from_saved_options(tmp_path):
    frame = pd.DataFrame({"x": [0,1,7,3,5,8,4,6], "y": [3,5,1,7,4,8,0,6]})
    root, run, _ = _source_project(tmp_path, frame)
    client = TestClient(app, base_url="http://127.0.0.1")
    operation = "test.rank_correlations"

    def confirmed(request_id, spec):
        params = {"project_root": str(root)}
        body = {
            "mode": "preview", "request_id": request_id,
            "target": {"kind": "dataset_node", "run_id": run, "node_id": "stage:source", "artifact_id": "source_data"},
            "steps": [{"step_id": "rank", "operation_id": operation,
                       "spec": spec}],
        }
        preview = client.post("/operations/run", params=params, json=body)
        assert preview.status_code == 200, preview.text
        confirmation = {"mode": "confirm", **{key: preview.json()[key] for key in ("request_id", "preview_id", "fingerprint")}}
        response = client.post("/operations/run", params=params, json=confirmation)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "completed", response.json()
        step, = response.json()["steps"]
        ref, = step["artifact_refs"]
        downloaded = client.get(f"/runs/{run}/artifacts/{ref['artifact_id']}", params=params)
        assert downloaded.status_code == 200, downloaded.text
        return downloaded.json(), response.json()["operation_record_id"]

    base_spec = {"input_mode": "frame", "column_bindings": {"columns": ["x", "y"]}, "options": {}}
    v2, original_record = confirmed("rank-v2", {**base_spec, "options": {"numerical_engine_version": "v2"}})
    assert v2["request"]["options"]["numerical_engine_version"] == "v2"
    result = v2["result"]["result"]
    assert result["correction_scope"] == "automatic_core"
    sp, kt = result["results"]
    for row in (sp, kt):
        assert row["computation"]["engine"] == "rust-stats-core"
        assert row["numerical_engine_version"] == "v2"
    assert (sp["statistic"], sp["p_value"]) == pytest.approx((.23809523809523814, .57015632081576828), rel=1e-10, abs=0)
    assert (kt["statistic"], kt["p_value"]) == pytest.approx((.21428571428571427, .54841269841269846), rel=1e-10, abs=0)
    saved_spec = {key: v2["request"][key] for key in ("input_mode", "column_bindings", "options")}
    replay, replay_record = confirmed("rank-replay", saved_spec)
    assert replay_record != original_record
    assert replay["request_fingerprint"] == v2["request_fingerprint"]
    assert replay["result_sha256"] == v2["result_sha256"]
    legacy, _ = confirmed("rank-legacy", base_spec)
    assert legacy["request_fingerprint"] != v2["request_fingerprint"]
    assert all(row["computation"]["engine"] != "rust-stats-core" for row in legacy["result"]["result"]["results"])


def test_explicit_rank_version_survives_the_parallel_automatic_scan(monkeypatch):
    from workbench import statistical_tests

    frame = pd.DataFrame({"x": [0,1,7,3,5,8,4,6], "y": [3,5,1,7,4,8,0,6],
                          "group": ["a"] * 4 + ["b"] * 4})
    monkeypatch.setattr(statistical_tests, "_STATISTICS_PARALLEL_MIN_ROWS", 1)
    options = {"analysis_columns": list(frame)}
    original = statistical_tests.run_statistical_tests(frame, **options)
    selected = statistical_tests.run_statistical_tests(frame, **options, rank_correlation_engine_version="v2")
    rows = selected["rank_correlations"]["results"]
    assert len(rows) == 2
    assert all(row["computation"]["engine"] == "rust-stats-core" for row in rows)
    assert selected["t_tests"]["results"] == original["t_tests"]["results"]
