import json
import threading
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from workbench.api_errors import WorkbenchAPIError
from tests.operation_request_fixtures import RunRequests, post_project, post_csv_run, fetch_run
from workbench.api import app
from workbench.events import get_event_manager, terminal_status
from workbench.projects import create_project, create_run
from workbench.artifacts import write_json


@pytest.fixture(autouse=True)
def _reset_event_manager():
    get_event_manager()._reset_for_testing()


def test_app_execution_gateway_bootstrap_accepts_only_authorized_gateway():
    from workbench.app import configure_notebook_execution_gateway
    from workbench.capability_factory.notebook_bridge import AuthorizedCapabilityExecutionGateway

    class UntrustedGateway:
        def dispatch(self, **_kwargs):
            return None

    with pytest.raises(TypeError, match="AuthorizedCapabilityExecutionGateway"):
        configure_notebook_execution_gateway(UntrustedGateway())

    gateway = AuthorizedCapabilityExecutionGateway(binding_factory=lambda **_kwargs: None)
    with pytest.raises(ValueError, match="configure_capability_factory_runtime"):
        configure_notebook_execution_gateway(gateway)
    assert app.state.notebook_execution_gateway is None
    configure_notebook_execution_gateway(None)


def _upload_fixture(tmp_path, *, disturbance=False):
    client = TestClient(app)
    response = post_project(client, tmp_path, "demo")
    assert response.status_code == 200
    project_root = response.json()["project_root"]
    data = tmp_path / "data.csv"
    y = [1 + 2 * i for i in range(35)]
    if disturbance:
        y = [value + 0.5 * ((i * 7) % 5 - 2) for i, value in enumerate(y)]
    pd.DataFrame({"y": y, "x": list(range(35))}).to_csv(data, index=False)

    def submit():
        with data.open("rb") as handle:
            return post_csv_run(client, {"project_root": project_root, "mode": "auto", "y": "y", "x": "x"}, data.name, handle)

    return client, project_root, submit


def _start_upload(tmp_path, *, disturbance=False):
    client, root, submit = _upload_fixture(tmp_path, disturbance=disturbance)
    response = submit()
    assert response.status_code == 200
    assert response.json()["status"] == "running"
    return client, root, response.json()["run_id"]


def _drain(client, root, run_id):
    status = RunRequests(client, tries=120).wait(root, run_id, interval=0.5)
    assert status in ("completed", "blocked", "failed"), f"Run {run_id} did not reach a terminal status within 60s"
    get_event_manager().executor.submit(lambda: None).result(timeout=10)
    return status


@pytest.fixture
def completed_run(tmp_path: Path):
    run = _start_upload(tmp_path, disturbance=True)
    assert _drain(*run) == "completed"
    return run


def test_api_creates_project_and_runs_upload(tmp_path: Path):
    _drain(*_start_upload(tmp_path))


def test_create_project_invalid_parent_returns_structured_422(tmp_path: Path):
    parent_file = tmp_path / "not-a-directory"
    parent_file.write_text("not a directory", encoding="utf-8")
    client = TestClient(app, raise_server_exceptions=False)

    response = post_project(client, parent_file, "demo")

    assert response.status_code == 422
    payload = response.json()
    assert payload["error"]["code"] == "INVALID_PATH"
    assert "parent" in payload["error"]["details"]


def test_create_project_rejects_dot_names(tmp_path: Path):
    client = TestClient(app, raise_server_exceptions=False)

    for name in (".", ".."):
        response = post_project(client, tmp_path, name)
        assert response.status_code == 422
        payload = response.json()
        assert payload["error"]["code"] == "INVALID_PATH"
        assert payload["error"]["details"]["field"] == "name"
    # The rejected attempts must not scaffold project files at or above parent.
    assert not (tmp_path / "project.yaml").exists()
    assert not (tmp_path.parent / "project.yaml").exists()


def test_api_rejects_oversized_upload_and_slot_released(
    tmp_path: Path,
):
    client = TestClient(app)
    response = post_project(client, tmp_path, "demo")
    project_root = Path(response.json()["project_root"])
    (project_root / "config.yml").write_text(
        "max_single_file_gb: 0.000000001\n", encoding="utf-8"
    )
    data = tmp_path / "large.csv"
    data.write_text("y,x\n1,2\n3,4\n", encoding="utf-8")

    with data.open("rb") as handle:
        run_response = client.post(
            "/runs",
            data={"project_root": str(project_root), "mode": "auto", "y": "y", "x": "x"},
            files={"file": ("large.csv", handle, "text/csv")},
        )

    assert run_response.status_code == 413
    # Slot should be released — a subsequent run in a different project should succeed
    r2 = post_project(client, tmp_path, "demo2")
    proot2 = r2.json()["project_root"]
    small = tmp_path / "small.csv"
    pd.DataFrame({"y": [1, 2, 3], "x": [4, 5, 6]}).to_csv(small, index=False)
    with small.open("rb") as handle:
        rr2 = client.post(
            "/runs",
            data={"project_root": str(proot2), "mode": "auto", "y": "y", "x": "x"},
            files={"file": ("small.csv", handle, "text/csv")},
        )
    assert rr2.status_code == 200
    assert rr2.json()["status"] == "running"
    _drain(client, proot2, rr2.json()["run_id"])


def test_list_runs_returns_summary_for_completed_run(completed_run):
    client, project_root, _run_id = completed_run

    list_response = client.get("/runs", params={"project_root": project_root})

    assert list_response.status_code == 200
    payload = list_response.json()
    assert "runs" in payload
    assert len(payload["runs"]) == 1
    summary = payload["runs"][0]
    assert summary["status"] == "completed"
    assert summary["mode"] == "auto"
    assert summary["y"] == "y"
    assert summary["x"] == ["x"]
    assert "started_at" in summary
    assert "run_id" in summary


def test_list_runs_falls_back_to_the_directory_name_for_a_manifest_without_run_id(
    completed_run,
):
    """A run directory IS its run id, so a thin manifest is still identifiable.

    Hand-seeded fixture runs (and any partially written manifest) used to list
    as `run_id: null`, which no consumer can key, navigate to, or render.
    """

    client, project_root, _run_id = completed_run
    thin = Path(project_root) / "runs" / "run-hand-seeded"
    thin.mkdir(parents=True)
    (thin / "run_manifest.json").write_text(json.dumps({"status": "completed"}))

    payload = client.get("/runs", params={"project_root": project_root}).json()

    summaries = {run["run_id"]: run for run in payload["runs"]}
    assert None not in summaries
    assert "run-hand-seeded" in summaries
    assert summaries["run-hand-seeded"]["status"] == "completed"


def test_list_runs_returns_empty_for_project_with_no_runs(tmp_path: Path):
    client = TestClient(app)
    response = post_project(client, tmp_path, "demo")
    project_root = response.json()["project_root"]

    list_response = client.get("/runs", params={"project_root": project_root})

    assert list_response.status_code == 200
    assert list_response.json() == {"runs": []}


def test_list_runs_returns_invalid_path_for_missing_project(tmp_path: Path):
    client = TestClient(app)
    list_response = client.get(
        "/runs", params={"project_root": str(tmp_path / "does_not_exist")}
    )

    assert list_response.status_code == 404
    assert list_response.json() == {
        "error": {
            "code": "PROJECT_NOT_FOUND",
            "message": f"Project not found: {tmp_path / 'does_not_exist'}",
            "details": {"project_root": str(tmp_path / "does_not_exist")},
        }
    }


def test_get_run_detail_returns_artifact_counts(completed_run):
    client, project_root, run_id = completed_run

    detail_response = fetch_run(client, run_id, project_root)

    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["run_id"] == run_id
    assert detail["status"] == "completed"
    assert detail["y"] == "y"
    assert detail["x"] == ["x"]
    assert "artifact_counts" in detail
    assert isinstance(detail["artifact_counts"], dict)
    assert sum(detail["artifact_counts"].values()) > 0
    assert detail["errors"] == {"issues": []}
    assert detail["model_results"][0]["model_id"] == "ols_1"
    assert "x" in detail["model_results"][0]["coefficients"]


def test_get_run_detail_normalizes_stale_categorical_candidate(tmp_path: Path):

    client = TestClient(app)
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    write_json(
        run.root / "run_manifest.json",
        {
            "run_id": run.run_id,
            "status": "completed",
            "mode": "auto",
            "started_at": "2026-05-08T00:00:00+00:00",
            "y": "continuous_score_y",
            "x": ["x7_region_code"],
            "lineage": [],
        },
    )
    write_json(
        run.root / "errors.json",
        {
            "issues": [
                {
                    "severity": "INFO",
                    "code": "CATEGORICAL_CANDIDATE",
                    "message": "Column 'x7_region_code' may be categorical (3 unique values). Consider one-hot encoding.",
                    "evidence": {"column": "x7_region_code", "nunique": 3},
                }
            ]
        },
    )
    write_json(
        run.root / "model_results" / "ols_1.json",
        {
            "model_id": "ols_1",
            "model_type": "ols_robust",
            "coefficients": {
                "Intercept": {"estimate": 1.0},
                "C(Q('x7_region_code'))[T.region_B]": {"estimate": 0.2},
            },
        },
    )

    detail_response = fetch_run(client, run.run_id, str(project.root))

    assert detail_response.status_code == 200
    issues = detail_response.json()["errors"]["issues"]
    assert not any(issue["code"] == "CATEGORICAL_CANDIDATE" for issue in issues)
    auto_dummy = [i for i in issues if i["code"] == "CATEGORICAL_AUTO_DUMMY_CODED"]
    assert len(auto_dummy) == 1
    assert auto_dummy[0]["severity"] == "INFO"
    assert auto_dummy[0]["code"] == "CATEGORICAL_AUTO_DUMMY_CODED"
    assert auto_dummy[0]["message"] == (
        "Column 'x7_region_code' was detected as categorical and automatically dummy-coded."
    )
    assert auto_dummy[0]["evidence"] == {"column": "x7_region_code", "preprocessing": "dummy_coded"}
    assert auto_dummy[0]["affected_stage"] == "data_cleaning"
    assert auto_dummy[0]["variables"] == ["x7_region_code"]
    assert auto_dummy[0]["template_key"] == "categorical_auto_dummy"
    assert auto_dummy[0]["issue_id"] == ""
    assert auto_dummy[0]["metric"] == ""
    assert auto_dummy[0]["value"] is None
    assert auto_dummy[0]["threshold"] is None
    assert auto_dummy[0]["recommended_action_key"] == ""
    assert auto_dummy[0]["is_user_action_required"] is False


def test_get_run_detail_returns_diagnostic_summary_preview(completed_run, monkeypatch):
    reads = []
    read = Path.read_text

    def tracked(path, *args, **kwargs):
        if path.name == "diagnostic_summary.json":
            reads.append(path)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", tracked)
    client, project_root, run_id = completed_run

    detail_response = fetch_run(client, run_id, project_root)

    assert detail_response.status_code == 200
    preview = detail_response.json()["diagnostic_summary_preview"]
    assert preview["available"] is True
    assert preview["preview_contract_version"] == "1.0"
    assert preview["preview_status"] == "complete"
    assert preview["run_lifecycle_status"] == "completed"
    assert len(reads) == 1, "Build the preview and tables from one diagnostic summary"
    assert "run_status" in preview
    assert "trust_label" in preview
    assert "trust_counts" in preview
    assert "model_identity" in preview
    assert "primary_reasons" in preview
    assert "artifact_manifest" in preview
    assert "diagnostic_highlights" in preview
    assert "recommended_actions" in preview


@pytest.mark.parametrize("published", [False, True])
def test_run_detail_uses_only_the_published_generation(tmp_path, published):
    root = create_project(tmp_path, "demo").root
    run = create_run(root, mode="auto")
    client = TestClient(app)
    manager = get_event_manager()
    key = manager.register_run(run.run_id, run.root / "workflow_log.jsonl")
    manager.mark_active(key)
    try:
        manifest = {"run_id": run.run_id, "status": "running", "mode": "auto", "lineage": [], "y": "y", "x": ["x"]}
        write_json(run.root / "run_manifest.json", manifest)
        path = "model_results/fit.json"
        write_json(run.root / path, {"model_id": "fit", "model_type": "ols", "coefficients": {"x": {"estimate": 7}}})
        if published:
            write_json(run.root / "artifacts_index.json", {"schema_version": 1, "artifacts": [
                {"artifact_id": "fit", "artifact_type": "model_result", "path": path, "sha256": "0" * 64}]})
        write_json(run.root / "diagnostic_summary.json", {"table_1": [{"value": 7}]})
        response = fetch_run(client, run.run_id, str(root))
        assert response.status_code == 200, response.text
        detail = response.json()
        assert detail["status"] == "running" and detail["diagnostic_summary_preview"]["preview_status"] == "pending"
        assert detail["model_results"] == detail["table_1"] == []
        export = client.post(f"/runs/{run.run_id}/report/result-table-export", params={"project_root": str(root)},
                             json={"sections": ["table_1"]})
        assert export.status_code == 409 and export.json()["error"]["code"] == "RESULT_TABLE_EXPORT_UNAVAILABLE"
        if published:
            write_json(run.root / "run_manifest.json", dict(manifest, status="completed"))
            response = fetch_run(client, run.run_id, str(root))
            assert response.status_code == 422 and response.json()["error"]["code"] == "MODEL_RESULT_SOURCE_CHANGED"
    finally:
        manager.release_slot(key)


def test_running_run_returns_pending_preview(tmp_path: Path):
    """A manually-written 'running' manifest returns preview_status=pending
    only when the worker is still active."""

    client = TestClient(app)
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    write_json(
        run.root / "run_manifest.json",
        {
            "run_id": run.run_id,
            "status": "running",
            "mode": "auto",
            "started_at": "2026-05-11T00:00:00+00:00",
            "y": "y", "x": ["x1"],
            "lineage": [],
        },
    )
    # Register the run as active so _mark_interrupted_if_dead leaves it alone
    events = get_event_manager()
    events.register_run(run.run_id, run.root / "workflow_log.jsonl")
    events.mark_active(run.run_id)

    detail_response = fetch_run(client, run.run_id, str(project.root))

    assert detail_response.status_code == 200
    preview = detail_response.json()["diagnostic_summary_preview"]
    assert preview["available"] is False
    assert preview["preview_status"] == "pending"
    assert preview["trust_label"] == "analysis_running"
    assert preview["run_lifecycle_status"] == "running"


def test_legacy_run_without_diagnostic_summary_returns_legacy_fallback(tmp_path: Path):
    """Completed run with no diagnostic_summary.json → legacy_unavailable."""

    client = TestClient(app)
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    write_json(
        run.root / "run_manifest.json",
        {
            "run_id": run.run_id,
            "status": "completed",
            "mode": "auto",
            "started_at": "2026-05-11T00:00:00+00:00",
            "y": "y", "x": ["x1"],
            "lineage": [],
        },
    )

    detail_response = fetch_run(client, run.run_id, str(project.root))

    assert detail_response.status_code == 200
    preview = detail_response.json()["diagnostic_summary_preview"]
    assert preview["available"] is False
    assert preview["preview_status"] == "unavailable"
    assert preview["trust_label"] == "legacy_unavailable"
    assert any("missing" in w for w in preview["contract_warnings"])


def test_malformed_diagnostic_summary_via_api_returns_contract_unavailable(tmp_path: Path):
    """diagnostic_summary.json with invalid JSON → contract_unavailable."""

    client = TestClient(app)
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    write_json(
        run.root / "run_manifest.json",
        {
            "run_id": run.run_id,
            "status": "completed",
            "mode": "auto",
            "started_at": "2026-05-11T00:00:00+00:00",
            "y": "y", "x": ["x1"],
            "lineage": [],
        },
    )
    (run.root / "diagnostic_summary.json").write_text("not json", encoding="utf-8")

    detail_response = fetch_run(client, run.run_id, str(project.root))

    assert detail_response.status_code == 200
    preview = detail_response.json()["diagnostic_summary_preview"]
    assert preview["available"] is False
    assert preview["preview_status"] == "malformed"
    assert preview["trust_label"] == "contract_unavailable"


def test_get_run_detail_returns_run_not_found(tmp_path: Path):
    client = TestClient(app)
    response = post_project(client, tmp_path, "demo")
    project_root = response.json()["project_root"]

    detail_response = client.get(
        "/runs/missing-run", params={"project_root": project_root}
    )

    assert detail_response.status_code == 404
    assert detail_response.json()["error"]["code"] == "RUN_NOT_FOUND"


def test_resolve_run_root_rejects_path_escape(tmp_path: Path):
    from workbench.api import _resolve_run_root

    client = TestClient(app)
    response = post_project(client, tmp_path, "demo")
    project_root = response.json()["project_root"]

    with pytest.raises(WorkbenchAPIError) as exc_info:
        _resolve_run_root(project_root, "../escape")

    assert exc_info.value.code == "INVALID_PATH"
    assert exc_info.value.status_code == 400


def test_list_artifacts_groups_by_type(completed_run):
    client, project_root, run_id = completed_run

    artifacts_response = client.get(
        f"/runs/{run_id}/artifacts", params={"project_root": project_root}
    )

    assert artifacts_response.status_code == 200
    payload = artifacts_response.json()
    assert "groups" in payload
    by_type = {group["artifact_type"]: group for group in payload["groups"]}
    assert "report" in by_type
    assert "model_result" in by_type
    report_items = by_type["report"]["items"]
    assert any(item["artifact_id"] == "report_html" for item in report_items)
    for group in payload["groups"]:
        for item in group["items"]:
            assert "artifact_id" in item
            assert "path" in item
            assert "step" in item


def test_download_artifact_returns_file_with_attachment_disposition(completed_run):
    client, project_root, run_id = completed_run

    download_response = client.get(
        f"/runs/{run_id}/artifacts/report_html",
        params={"project_root": project_root},
    )

    assert download_response.status_code == 200
    assert "attachment" in download_response.headers["content-disposition"]
    assert b"<html" in download_response.content.lower()


def test_download_artifact_returns_artifact_not_found(completed_run):
    client, project_root, run_id = completed_run

    download_response = client.get(
        f"/runs/{run_id}/artifacts/does_not_exist",
        params={"project_root": project_root},
    )

    assert download_response.status_code == 404
    assert download_response.json()["error"]["code"] == "ARTIFACT_NOT_FOUND"


def test_resolve_artifact_path_rejects_escape(tmp_path: Path):
    from workbench.api import _resolve_artifact_path

    run_root = tmp_path / "runs" / "r1"
    run_root.mkdir(parents=True)
    record = {"artifact_id": "x", "path": "../../etc/passwd"}

    with pytest.raises(WorkbenchAPIError) as exc_info:
        _resolve_artifact_path(run_root, record)

    assert exc_info.value.code == "INVALID_PATH"
    assert exc_info.value.status_code == 400


def test_download_artifact_returns_not_found_when_file_missing_on_disk(completed_run):
    client, project_root, run_id = completed_run

    # Registry says the report exists; delete the actual file behind it.
    report_file = Path(project_root) / "runs" / run_id / "reports" / "report.html"
    assert report_file.is_file()
    report_file.unlink()

    download_response = client.get(
        f"/runs/{run_id}/artifacts/report_html",
        params={"project_root": project_root},
    )

    assert download_response.status_code == 404
    assert download_response.json()["error"]["code"] == "ARTIFACT_NOT_FOUND"


def test_get_report_returns_html(completed_run):
    client, project_root, run_id = completed_run

    report_response = client.get(
        f"/runs/{run_id}/report", params={"project_root": project_root}
    )

    assert report_response.status_code == 200
    assert report_response.headers["content-type"].startswith("text/html")
    assert b"<html" in report_response.content.lower()


def test_get_report_returns_report_not_found_when_missing(tmp_path: Path):

    create_project(tmp_path, "demo")
    project_root = tmp_path / "demo"
    run = create_run(project_root, mode="auto")

    client = TestClient(app)
    report_response = client.get(
        f"/runs/{run.run_id}/report", params={"project_root": str(project_root)}
    )

    assert report_response.status_code == 404
    assert report_response.json()["error"]["code"] == "REPORT_NOT_FOUND"


@pytest.mark.parametrize(("version", "error"), [
    (None, None), (1, None), (2, "REGISTRY_VERSION_UNSUPPORTED"), ("1", "REGISTRY_VERSION_INVALID"),
    (0, "REGISTRY_VERSION_INVALID"), (True, "REGISTRY_VERSION_INVALID"),
], ids=["legacy", "current", "future", "string", "zero", "bool"])
def test_artifacts_index_schema_version(tmp_path, version, error):
    from workbench.api import _read_artifacts_index

    root = create_project(tmp_path, "proj").root / "runs/r1"
    root.mkdir()
    index = {"artifacts": []}
    if version is not None:
        index["schema_version"] = version
    if not error:
        index["artifacts"].append({"artifact_id": "a", "path": "a.txt", "artifact_type": "data", "step": "ingest", "sha256": "x"})
        (root / "a.txt").write_text("content", encoding="utf-8")
    (root / "artifacts_index.json").write_text(json.dumps(index), encoding="utf-8")
    if error:
        with pytest.raises(WorkbenchAPIError) as exc:
            _read_artifacts_index(root)
        assert exc.value.code == error
    else:
        assert _read_artifacts_index(root)["artifacts"] == index["artifacts"]


def test_artifacts_list_and_download_use_schema_validated_index(completed_run):
    client, project_root, run_id = completed_run

    list_resp = client.get(
        f"/runs/{run_id}/artifacts", params={"project_root": project_root}
    )
    assert list_resp.status_code == 200
    assert "groups" in list_resp.json()

    dl_resp = client.get(
        f"/runs/{run_id}/artifacts/report_html",
        params={"project_root": project_root},
    )
    assert dl_resp.status_code == 200


@pytest.mark.parametrize("retry", [False, True], ids=["immediate", "busy"])
def test_running_upload_holds_its_slot(tmp_path, monkeypatch, retry):
    from workbench.services import run_service

    client, root, submit = _upload_fixture(tmp_path)
    worker = run_service._run_workflow
    blocker = threading.Event()

    def hold(*args, **kwargs):
        assert blocker.wait(15)
        return worker(*args, **kwargs)

    monkeypatch.setattr(run_service, "_run_workflow", hold)
    try:
        response = submit()
        assert response.status_code == 200
        assert response.json()["status"] == "running"
        assert "run_id" in response.json()
        if retry:
            assert submit().status_code == 429
    finally:
        blocker.set()
    _drain(client, root, response.json()["run_id"])


def _stream(client, root, run_id):
    with client.stream("GET", f"/runs/{run_id}/events", params={"project_root": root}) as stream:
        assert stream.status_code == 200
        return [json.loads(line[6:]) for line in stream.iter_lines() if line.startswith("data: ")]


@pytest.mark.parametrize("reconnect", [False, True], ids=["live", "reconnect"])
def test_sse_streams_step_events(tmp_path, reconnect):
    run = _start_upload(tmp_path)
    if reconnect:
        _drain(*run)
    events = _stream(*run)
    names = [e["event"] for e in events]
    assert "step_start" in names and "step_complete" in names
    assert [e["sequence"] for e in events] == list(range(len(events)))
    assert [terminal_status(e) for e in events if terminal_status(e)] == [_drain(*run)]
    if reconnect:
        assert _stream(*run) == events


def test_sse_interrupted_for_dead_run(tmp_path: Path):
    """Manually-written 'running' manifest with no worker → SSE returns interrupted."""
    from workbench.orchestrator import _write_manifest, _lineage
    from datetime import datetime, timezone

    client = TestClient(app)
    proot = tmp_path / "demo"
    create_project(tmp_path, "demo")
    run = create_run(proot, mode="auto")
    _write_manifest(
        run.root, run.run_id, "auto", "running",
        _lineage([tmp_path / "data.csv"]),
        started_at=datetime.now(timezone.utc).isoformat(),
        y="y", x=["x"],
    )

    with client.stream(
        "GET", f"/runs/{run.run_id}/events",
        params={"project_root": str(proot)},
    ) as stream:
        events: list[str] = []
        for line in stream.iter_lines():
            if line.startswith("event: "):
                events.append(line[len("event: "):].strip())

    assert "workflow_interrupted" in events

    # Verify errors.json was written
    errors_path = run.root / "errors.json"
    assert errors_path.is_file()
    errors = json.loads(errors_path.read_text())
    codes = [i["code"] for i in errors.get("issues", [])]
    assert "WORKFLOW_INTERRUPTED" in codes


def test_post_runs_file_persisted_in_run_dir(tmp_path):
    client, root, run_id = _start_upload(tmp_path)
    uploads = Path(root) / "runs" / run_id / "_uploads"
    assert uploads.is_dir() and (uploads / "data.csv").is_file()
    _drain(client, root, run_id)
    detail = fetch_run(client, run_id, root)
    assert any("_uploads" in item.get("source", "") for item in detail.json().get("lineage", []))


@pytest.mark.parametrize(("route", "outcome"), [("/runs", "y"), ("/runs/batch", "y_list")])
def test_runs_reject_missing_project_with_404(tmp_path, route, outcome):
    data = tmp_path / "data.csv"
    data.write_text("y,x\n1,2\n3,4\n", encoding="utf-8")
    with data.open("rb") as handle:
        resp = TestClient(app).post(
            route, data={"project_root": str(tmp_path / "does_not_exist"), "mode": "auto", outcome: "y", "x": "x"},
            files={"file": ("data.csv", handle, "text/csv")},
        )
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "PROJECT_NOT_FOUND"
