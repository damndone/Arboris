from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from tests.operation_request_fixtures import project_request
from workbench.artifacts import sha256_file, write_json
from workbench.graph_model import BranchRef, Graph, Node, NodeKind, Stage
from workbench.graph_store import GraphStore
from tests.test_data_column_cast import _source_project
from workbench.app import app
from workbench.lineage.headset import _dataset_artifacts


def _request(run_id: str, artifact_id: str) -> dict:
    return {
        "source_run_id": run_id,
        "source_node_id": "stage:source",
        "source_artifact_id": artifact_id,
        "operation": "summarize",
        "selected_columns": ["bdsnew", "pfl"],
        "filters": [
            {"column": "year", "operator": "eq", "value": 1998},
            {"column": "middle", "operator": "eq", "value": 0},
        ],
    }


def _raw_stage_project(tmp_path: Path, frame: pd.DataFrame) -> tuple[Path, str, str]:
    project = tmp_path / "raw-project"
    run_id = "run_raw"
    run_root = project / "runs" / run_id
    raw_dir = run_root / "raw_snapshot"
    raw_dir.mkdir(parents=True)
    raw_path = raw_dir / "newschool9816.csv"
    frame.to_csv(raw_path, index=False)
    artifact_id = "raw_newschool9816.csv"
    write_json(
        run_root / "artifacts_index.json",
        {
            "schema_version": 1,
            "artifacts": [
                {
                    "artifact_id": artifact_id,
                    "path": "raw_snapshot/newschool9816.csv",
                    "artifact_type": "raw_data",
                    "step": "ingestion",
                    "sha256": sha256_file(raw_path),
                    "inputs": [],
                }
            ],
        },
    )
    node = Node(
        id="stage:raw",
        kind=NodeKind.DATASET_STAGE,
        display_label="Raw input data",
        created_at="2026-07-24T00:00:00+00:00",
        parent_stage_id=None,
        branch_id="main",
        payload_ref=None,
        summary=f"Raw: {len(frame)} rows",
        stage=Stage.SOURCE,
    )
    GraphStore(project / "runs").write(
        Graph(
            schema_version=3,
            run_id=run_id,
            nodes={node.id: node},
            edges={},
            branches={"main": BranchRef("main", None, (node.id,))},
        )
    )
    return project, run_id, artifact_id


def test_statistical_exploration_preview_resolves_raw_stage_without_payload_ref(
    tmp_path: Path,
) -> None:
    project, run_id, artifact_id = _raw_stage_project(
        tmp_path,
        pd.DataFrame({"year": [1998, 2002], "bdsnew": [101015, 531075]}),
    )

    response = TestClient(app).post(
        "/statistical-explorations/preview",
        params={"project_root": str(project)},
        json={
            "source_run_id": run_id,
            "source_node_id": "stage:raw",
            "source_artifact_id": artifact_id,
            "operation": "summarize",
            "selected_columns": ["bdsnew"],
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["preview"]["result"]["filtered_row_count"] == 2


def test_every_exploration_operation_is_accepted_over_http(tmp_path: Path) -> None:
    """The HTTP request accepts every operation the exploration engine runs
    (the Frequencies option sends tabulate)."""
    from typing import get_args

    from workbench.http.statistical_exploration_routes import StatisticalExplorationRequest
    from workbench.statistical_exploration import ExplorationSpec

    accepted = set(get_args(StatisticalExplorationRequest.model_fields["operation"].annotation))
    assert accepted == set(ExplorationSpec.OPERATIONS)

    project, run_id, artifact_id = _raw_stage_project(
        tmp_path,
        pd.DataFrame({"sex": ["f", "m", "f"], "wage": [10.0, 12.0, 11.0]}),
    )
    response = TestClient(app).post(
        "/statistical-explorations/preview",
        params={"project_root": str(project)},
        json={
            "source_run_id": run_id,
            "source_node_id": "stage:raw",
            "source_artifact_id": artifact_id,
            "operation": "tabulate",
            "selected_columns": ["sex"],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["preview"]["result"]["operation"] == "tabulate"


@pytest.mark.parametrize(
    ("operation", "options", "expected_key"),
    [
        ("summarize_detail", {}, "variables"),
        ("misstable", {}, "variables"),
        ("corr", {}, "pairs"),
        ("summarize", {"group_by": "sex"}, "groups"),
    ],
)
def test_exploration_previews_satisfy_the_response_contract(
    tmp_path: Path, operation: str, options: dict, expected_key: str
) -> None:
    project, run_id, artifact_id = _raw_stage_project(
        tmp_path,
        pd.DataFrame(
            {"sex": ["f", "m", "f", "m"], "wage": [10.0, 12.0, None, 13.0], "hours": [30.0, 40.0, 35.0, 42.0]}
        ),
    )
    columns = ["wage"] if options.get("group_by") else ["wage", "hours"]
    response = TestClient(app).post(
        "/statistical-explorations/preview",
        params={"project_root": str(project)},
        json={
            "source_run_id": run_id,
            "source_node_id": "stage:raw",
            "source_artifact_id": artifact_id,
            "operation": operation,
            "selected_columns": columns,
            "options": options,
        },
    )
    assert response.status_code == 200, response.text
    assert expected_key in response.json()["preview"]["result"]


def test_grouped_statistical_exploration_confirm_exports_nested_rows_as_json(
    tmp_path: Path,
) -> None:
    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame(
            {
                "year": [1998, 1998, 2002],
                "bdsnew": [101015, 531075, 250000],
                "pfl": [6.3, 96.5, 25.0],
            }
        ),
    )
    request = {
        **_request(run_id, artifact_id),
        "selected_columns": ["bdsnew", "pfl"],
        "filters": [],
        "options": {"group_by": "year", "group_values": [1998, 2002]},
    }

    with TestClient(app) as client:
        preview = project_request(client.post, "/statistical-explorations/preview", project, request).json()["preview"]
        response = client.post(
            "/statistical-explorations/confirm",
            params={"project_root": str(project)},
            json={**request, "preview_fingerprint": preview["fingerprint"]},
        )

    assert response.status_code == 200, response.text
    assert {item["format"] for item in response.json()["exports"]} == {
        "html",
        "pdf",
        "xlsx",
    }


def test_statistical_exploration_preview_confirm_is_durable_and_idempotent(
    tmp_path: Path,
) -> None:
    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame(
            {
                "year": [1998, 1998, 2002],
                "bdsnew": [101015, 531075, 250000],
                "middle": [0, 0, 1],
                "pfl": [6.3, 96.5, 25.0],
            }
        ),
    )

    with TestClient(app) as client:
        preview_response = project_request(
            client.post, "/statistical-explorations/preview", project, _request(run_id, artifact_id))
        assert preview_response.status_code == 200
        preview = preview_response.json()["preview"]
        assert preview["status"] == "ready"
        assert preview["result"]["filtered_row_count"] == 2
        assert preview["fingerprint"]

        body = {
            **_request(run_id, artifact_id),
            "preview_fingerprint": preview["fingerprint"],
        }
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        start = Barrier(4)

        def confirm(_):
            start.wait(timeout=20)
            return project_request(client.post, "/statistical-explorations/confirm", project, body)

        with ThreadPoolExecutor(max_workers=4) as workers:
            first, *others = workers.map(confirm, range(4))
        second = project_request(client.post, "/statistical-explorations/confirm", project, body)
        assert all(response.status_code == 200 and response.json() == first.json() for response in others)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    first_record = first.json()["exploration"]
    second_record = second.json()["exploration"]
    assert second_record == first_record
    index = json.loads((project / "runs" / run_id / "artifacts_index.json").read_text())
    records = index["artifacts"]
    assert len([item for item in records if item["artifact_type"] == "statistical_exploration"]) == 1
    assert len([item for item in records if item["artifact_type"] == "transcript"]) == 1
    assert (project / "runs" / run_id / first_record["path"]).is_file()
    assert (project / "runs" / run_id / first_record["transcript_path"]).is_file()
    exports = first.json()["exports"]
    assert {item["format"] for item in exports} == {"html", "pdf", "xlsx"}
    for item in exports:
        assert (project / "runs" / run_id / item["path"]).is_file()
    assert len([item for item in records if item["artifact_type"] == "report"]) == 2
    assert len([item for item in records if item["artifact_type"] == "table_export"]) == 1


@pytest.mark.parametrize("during_publish", [False, True])
def test_statistical_exploration_confirm_fails_closed_when_source_changes(
    tmp_path: Path, during_publish, monkeypatch,
) -> None:
    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame({"year": [1998, 2002], "bdsnew": [1, 2], "middle": [0, 1]}),
    )

    with TestClient(app) as client:
        preview = client.post(
            "/statistical-explorations/preview",
            params={"project_root": str(project)},
            json={**_request(run_id, artifact_id), "selected_columns": ["bdsnew"]},
        ).json()["preview"]
        source_path = project / "runs" / run_id / "data.csv"
        def change_source():
            source_path.write_text(source_path.read_text() + "3,3,0\n", encoding="utf-8")

        if during_publish:
            from workbench import artifact_index
            original = artifact_index.artifact_index_transaction

            def replace(path, *, read_owners=()):
                change_source()
                return original(path, read_owners=read_owners)

            monkeypatch.setattr(artifact_index, "artifact_index_transaction", replace)
        else:
            change_source()
        response = project_request(client.post, "/statistical-explorations/confirm", project, {
            **_request(run_id, artifact_id),
            "selected_columns": ["bdsnew"],
            "preview_fingerprint": preview["fingerprint"],
        })

    assert source_path.read_text().endswith("3,3,0\n"), "Exercise the actual source change before rejecting publication"
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "STATISTICAL_EXPLORATION_STALE"


def test_statistical_exploration_routes_reject_untyped_extra_fields(tmp_path: Path) -> None:
    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame({"year": [1998], "bdsnew": [1]}),
    )
    response = TestClient(app).post(
        "/statistical-explorations/preview",
        params={"project_root": str(project)},
        json={**_request(run_id, artifact_id), "python_expression": "bdsnew + 1"},
    )

    assert response.status_code == 422


def test_raw_node_graph_decoration_exposes_compact_exploration_metadata(tmp_path: Path) -> None:
    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame({"year": [1998, 2002], "bdsnew": [1, 2]}),
    )
    with TestClient(app) as client:
        preview = project_request(client.post, "/statistical-explorations/preview", project, {
            **_request(run_id, artifact_id),
            "selected_columns": ["bdsnew"],
            "filters": [],
        }).json()["preview"]
        project_request(client.post, "/statistical-explorations/confirm", project, {
            **_request(run_id, artifact_id),
            "selected_columns": ["bdsnew"],
            "filters": [],
            "preview_fingerprint": preview["fingerprint"],
        })

    entries = _dataset_artifacts(project / "runs", run_id, "stage:source")
    exploration = [item for item in entries or [] if item.get("artifact_id", "").startswith("statistical_exploration_")]
    assert len(exploration) == 1
    assert exploration[0]["mime"] == "application/json"
    assert "result" not in exploration[0]
    assert "preview" not in exploration[0]
