from __future__ import annotations

import json
from tests.operation_request_fixtures import assert_status, project_get, RunRequests
from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from tests.test_pipeline_drafts_store import _make_draft
from tests.operation_request_fixtures import post_csv_run
from workbench.api import app
from workbench.lineage.pipeline_drafts import PipelineDraftStore
from workbench.lineage.node_write_validation import (
    NodeWriteOperationRequestV1,
    compute_context_fingerprint,
)


def _client() -> TestClient:
    return TestClient(app)


def _wait_terminal(client: TestClient, project_root: str, run_id: str, tries: int = 100) -> str:
    return RunRequests(client).wait(project_root, run_id, tries)


def _create_completed_run(client: TestClient, tmp_path: Path) -> tuple[str, str]:
    # POST /runs now requires a valid project root (v1.6.9 PROJECT_NOT_FOUND
    # symmetry); create_project guarantees runs/ at birth, so mirror that here.
    (tmp_path / "runs").mkdir(parents=True, exist_ok=True)
    csv = tmp_path / "input.csv"
    rows = "\n".join(f"{1 + 2 * i},{i},{i + 1}" for i in range(35))
    csv.write_text("y,x1,x2\n" + rows + "\n", encoding="utf-8")
    with csv.open("rb") as fh:
        response = post_csv_run(client, {
            "project_root": str(tmp_path),
            "mode": "auto",
            "model_type": "ols",
            "y": "y",
            "x": "x1",
        }, "input.csv", fh)
    assert_status(response, 200)
    run_id = response.json()["run_id"]
    assert _wait_terminal(client, str(tmp_path), run_id) == "completed"
    return run_id, str(tmp_path)


def _model_node(graph: dict) -> dict:
    nodes = graph["nodes"]
    if isinstance(nodes, dict):
        return next(n for n in nodes.values() if n.get("stage") == "model")
    return next(n for n in nodes if n.get("stage") == "model")


def _node_hash(project_root: str, run_id: str, node_id: str) -> str:
    path = Path(project_root) / "runs" / run_id / "node_index.json"
    index = json.loads(path.read_text(encoding="utf-8"))
    return str(index[node_id]["node_hash"])


def _context_fingerprint(
    project_root: str,
    run_id: str,
    node_id: str,
    node_hash: str,
    *,
    forest_node_key: str | None = None,
) -> str:
    request = NodeWriteOperationRequestV1(
        request_id="req_pipeline_draft",
        operation="rerun",
        context_version="node-operation-context/v1",
        context_fingerprint="pending",
        owner_run_id=run_id,
        op_node_id=node_id,
        node_hash=node_hash,
        forest_node_key=forest_node_key or node_hash,
        owner_resolution="single_candidate",
        active_head_run_id=run_id,
    )
    return compute_context_fingerprint(Path(project_root) / "runs", request)


def _create_draft_from_first_model_node(client, project_root, run_id, *, headset=False, mismatch=False):
    params = {"project_root": project_root}
    node = _model_node(client.get(f"/runs/{run_id}/graph", params=params).json())["id"]
    digest = _node_hash(project_root, run_id, node)
    key = f"{digest}::{node}" if headset else None
    request = dict(
        source_run_id=run_id, source_model_node_id=node, source_op_node_id=node,
        source_node_hash="wrong_hash" if mismatch else digest,
        source_context_fingerprint=_context_fingerprint(project_root, run_id, node, digest, forest_node_key=key),
    )
    if headset:
        request["source_forest_node_key"] = key
    response = client.post("/pipeline-drafts/from-node", params=params, json=request)
    if mismatch:
        assert response.status_code == 409
        assert response.json()["detail"] == "SOURCE_NODE_HASH_MISMATCH"
        return
    assert_status(response, 200)
    result = response.json()
    ref = result["draft"]["created_from"]
    assert ref["source_op_node_id"] == node and ref["source_forest_node_key"] == (key or digest)
    return result


@pytest.mark.parametrize("headset", [False, True])
def test_from_node_creates_draft_and_get_reads_hash(tmp_path, headset):
    client = _client()
    run, root = _create_completed_run(client, tmp_path)
    payload = _create_draft_from_first_model_node(client, root, run, headset=headset)
    assert payload["draft"]["default_execution_mode"] == "rerun_child"
    path = f"/pipeline-drafts/{payload['draft']['draft_id']}"
    params = {"project_root": root}
    found = client.get(path, params=params)
    assert found.status_code == 200 and found.json()["draft_hash"] == payload["draft_hash"]
    edited = client.patch(path, params=params, json={
        "base_draft_hash": payload["draft_hash"], "model_node_id": "model_1", "params": {"focal_x": ["x1"]},
    })
    assert_status(edited, 200)
    mode = {"execution_mode": "rerun_child"}
    review = client.post(path + "/validate", params=params, json=mode).json()
    assert review["executable"] and review["validated_draft_hash"] == edited.json()["draft_hash"]
    result = client.post(path + "/execute", params=params, json={**mode, "validated_draft_hash": edited.json()["draft_hash"]})
    assert_status(result, 200)
    child = result.json()["run_id"]
    assert _wait_terminal(client, root, child) == "completed"
    saved = json.loads((tmp_path / "runs" / child / "run_inputs.json").read_text())
    assert saved["form"]["focal_x"] == "x1"


def test_from_node_hash_mismatch_fails_closed(tmp_path):
    client = _client()
    run_id, project_root = _create_completed_run(client, tmp_path)
    _create_draft_from_first_model_node(client, project_root, run_id, mismatch=True)
    assert not (tmp_path / "data" / "pipeline_drafts").exists()


def _submitted_model_draft(tmp_path):
    client = _client()
    run_id, project_root = _create_completed_run(client, tmp_path)
    create = _create_draft_from_first_model_node(client, project_root, run_id)
    return client, project_root, run_id, create, create["draft"]["draft_id"]


def _reviewed_draft(tmp_path):
    client, root, run, creation, draft = _submitted_model_draft(tmp_path)
    path = f"/pipeline-drafts/{draft}"
    params = {"project_root": root}
    request = {"execution_mode": "rerun_child"}

    def post(action, **extra):
        return client.post(f"{path}/{action}", params=params, json={**request, **extra})

    checked = post("validate").json()
    assert checked["executable"]
    request["validated_draft_hash"] = checked["validated_draft_hash"]
    return post, tmp_path / "runs" / run, creation["draft"]["created_from"]


@pytest.mark.parametrize("change", ["upload", "form", "filename", "node", "version", "manifest", "implicit"])
def test_a_reviewed_draft_rechecks_the_exact_source_before_dispatch(tmp_path, change):
    from workbench.lineage.upload_store import store_upload_bytes
    post, parent, source = _reviewed_draft(tmp_path)
    path = parent / {"manifest": "run_manifest.json", "node": "node_index.json"}.get(change, "run_inputs.json")
    value = json.loads(path.read_text())
    if change == "node":
        value[source["source_op_node_id"]]["node_hash"] = "a" * 64
    elif change == "upload":
        value["upload"]["sha256"] = store_upload_bytes(tmp_path, b"y,x1,x2\n4,2,1\n", filename="input.csv")
    elif change == "manifest":
        value["run_id"] = "another"
    elif change == "implicit":
        summary = value["contract_summary"]
        summary["covariance_explicit"] = not summary["covariance_explicit"]
    elif change == "form":
        value["form"]["x"] = "x2"
    elif change == "version":
        value.pop("estimation_engine_versions")
    else:
        value["upload"]["filename"] = "other.csv"
    path.write_text(json.dumps(value))
    validation = post("validate").json()
    result = post("execute")
    if result.status_code == 200:
        from workbench.events import get_event_manager
        get_event_manager().executor.submit(int, 0).result(timeout=30)
    assert result.status_code == 409, "Do not submit a draft against a changed source"
    assert not validation["executable"] and not validation.get("validated_draft_hash")
    assert list(parent.parent.iterdir()) == [parent]


def test_a_draft_retry_cannot_claim_an_unrelated_execution(tmp_path):
    post, parent, _ = _reviewed_draft(tmp_path)
    child = post("execute").json()["run_id"]
    from workbench.events import get_event_manager
    get_event_manager().executor.submit(int, 0).result(timeout=30)
    receipt, = PipelineDraftStore(tmp_path).drafts_dir.glob("*.execution.json")
    record = json.loads(receipt.read_text())
    assert record["run_id"] == child
    snapshot = parent.parent / child / "executed_pipeline_draft.json"
    saved = json.loads(snapshot.read_text())

    def conflict():
        result = post("execute")
        assert result.status_code == 409, "Verify the draft and the registered child before reusing a receipt"
        assert result.json()["detail"] == "DRAFT_IDEMPOTENCY_CONFLICT"

    for wrong in ({"run_id": parent.name}, {"receipt": "different"}, {"execution_request": {}},
                  {"draft": dict(saved["draft"], graph={})}):
        snapshot.write_text(json.dumps({**saved, **wrong}))
        conflict()
    snapshot.write_text(json.dumps(saved))
    receipt.write_text(json.dumps(dict(record, run_id=parent.name)))
    conflict()
    receipt.rename(receipt.with_suffix(".lost"))
    conflict()
    receipt.write_text(json.dumps(record))
    assert post("execute").json()["run_id"] == child
    assert len(list(parent.parent.iterdir())) == 2


def test_unbound_legacy_drafts_remain_readable_but_require_source_review(tmp_path):
    client, root, _, result, draft_id = _submitted_model_draft(tmp_path)
    ref = result["draft"]["created_from"]
    ref.pop("rerun_input_fingerprint")
    ref.pop("source_forest_node_key")
    store = PipelineDraftStore(tmp_path)
    draft = store.get(draft_id).draft
    draft["created_from"] = ref
    store._path(draft_id).write_text(json.dumps(draft))
    url, params = f"/pipeline-drafts/{draft_id}", {"project_root": root}
    found = client.get(url, params=params).json()
    assert found["draft"]["created_from"] == ref
    request = {"execution_mode": "rerun_child", "validated_draft_hash": found["draft_hash"]}
    review = client.post(url + "/validate", params=params, json=request).json()
    assert not review["executable"] and review["checks"][0]["code"] == "SOURCE_REVIEW_REQUIRED"
    assert client.post(url + "/execute", params=params, json=request).status_code == 409


def test_patch_requires_base_hash_and_validate_returns_hash(tmp_path: Path) -> None:
    client, project_root, _run_id, create, draft_id = _submitted_model_draft(tmp_path)
    stale = client.patch(
        f"/pipeline-drafts/{draft_id}",
        params={"project_root": project_root},
        json={
            "model_node_id": "model_1",
            "base_draft_hash": "stale",
            "params": {"model_type": "ols", "covariance": "robust", "focal_x": []},
        },
    )
    assert stale.status_code == 409
    ok = client.patch(
        f"/pipeline-drafts/{draft_id}",
        params={"project_root": project_root},
        json={
            "model_node_id": "model_1",
            "base_draft_hash": create["draft_hash"],
            "params": {"model_type": "ols", "covariance": "robust", "focal_x": []},
        },
    )
    assert_status(ok, 200)
    validate = client.post(
        f"/pipeline-drafts/{draft_id}/validate",
        params={"project_root": project_root},
        json={"execution_mode": "rerun_child"},
    )
    assert validate.status_code == 200
    assert validate.json()["validated_draft_hash"] == ok.json()["draft_hash"]


def test_patch_rejects_params_outside_editable_schema_options(tmp_path: Path) -> None:
    client = _client()
    run_id, project_root = _create_completed_run(client, tmp_path)
    create = _create_draft_from_first_model_node(client, project_root, run_id)
    draft_id = create["draft"]["draft_id"]
    model = next(node for node in create["draft"]["graph"]["nodes"] if node["node_type"] == "model")

    response = client.patch(
        f"/pipeline-drafts/{draft_id}",
        params={"project_root": project_root},
        json={
            "model_node_id": "model_1",
            "base_draft_hash": create["draft_hash"],
            "params": {**model["params"], "covariance": "not_allowed"},
        },
    )

    assert response.status_code == 422
    assert "INVALID_PARAM_OPTION" in response.json()["detail"]


def test_patch_auto_mode_draft_edits_without_touching_model_type(tmp_path: Path) -> None:
    """P1 (v1.6.10): a draft forked from an auto-mode run carries
    params.model_type='auto', which is absent from the editable_schema's
    concrete-family options. A full-params PATCH that leaves model_type as the
    inherited 'auto' (e.g. editing only covariance) must succeed — it used to
    422 with INVALID_PARAM_OPTION on the untouched 'auto', making EVERY draft
    forked from an auto-mode run un-editable."""
    client = _client()
    (tmp_path / "runs").mkdir(parents=True, exist_ok=True)
    csv = tmp_path / "input.csv"
    rows = "\n".join(f"{1 + 2 * i},{i},{i + 1}" for i in range(35))
    csv.write_text("y,x1,x2\n" + rows + "\n", encoding="utf-8")
    with csv.open("rb") as fh:
        resp = post_csv_run(client, {
            "project_root": str(tmp_path), "mode": "auto", "model_type": "auto", "y": "y", "x": "x1",
        }, "input.csv", fh)
    assert_status(resp, 200)
    run_id = resp.json()["run_id"]
    _wait_terminal(client, str(tmp_path), run_id)
    project_root = str(tmp_path)

    create = _create_draft_from_first_model_node(client, project_root, run_id)
    draft_id = create["draft"]["draft_id"]
    model = next(n for n in create["draft"]["graph"]["nodes"] if n["node_type"] == "model")
    # P1 precondition: the inherited model_type is the auto sentinel, and it is
    # NOT among the model_type control's options.
    assert model["params"].get("model_type") == "auto"
    controls = {c["key"]: c for c in model["editable_schema"]}
    mt_opts = [o.get("value") if isinstance(o, dict) else o
               for o in controls.get("model_type", {}).get("options", [])]
    assert "auto" not in mt_opts

    # Edit a real, in-options covariance value; leave model_type as inherited 'auto'.
    cov = controls.get("covariance", {})
    cov_opts = [o.get("value") if isinstance(o, dict) else o for o in cov.get("options", [])]
    new_cov = next((o for o in cov_opts if o != model["params"].get("covariance")),
                   model["params"].get("covariance"))
    ok = client.patch(
        f"/pipeline-drafts/{draft_id}",
        params={"project_root": project_root},
        json={
            "model_node_id": "model_1",
            "base_draft_hash": create["draft_hash"],
            "params": {**model["params"], "covariance": new_cov},
        },
    )
    assert_status(ok, 200)

    # Guard: actually CHANGING model_type to a bogus family is still rejected.
    bad = client.patch(
        f"/pipeline-drafts/{draft_id}",
        params={"project_root": project_root},
        json={
            "model_node_id": "model_1",
            "base_draft_hash": ok.json()["draft_hash"],
            "params": {**model["params"], "model_type": "bogus_family"},
        },
    )
    assert bad.status_code == 422


def test_validate_does_not_create_run_or_snapshot(tmp_path: Path) -> None:
    client = _client()
    run_id, project_root = _create_completed_run(client, tmp_path)
    create = _create_draft_from_first_model_node(client, project_root, run_id)
    draft_id = create["draft"]["draft_id"]
    runs_before = {path.name for path in (tmp_path / "runs").iterdir() if path.is_dir()}

    validate = client.post(
        f"/pipeline-drafts/{draft_id}/validate",
        params={"project_root": project_root},
        json={"execution_mode": "rerun_child"},
    )

    assert_status(validate, 200)
    assert validate.json()["executable"] is True
    runs_after = {path.name for path in (tmp_path / "runs").iterdir() if path.is_dir()}
    assert runs_after == runs_before
    assert not list((tmp_path / "runs").glob("*/executed_pipeline_draft.json"))


def test_execute_rejects_new_run_and_stale_hash(tmp_path: Path) -> None:
    client, project_root, _run_id, create, draft_id = _submitted_model_draft(tmp_path)
    new_run = client.post(
        f"/pipeline-drafts/{draft_id}/execute",
        params={"project_root": project_root},
        json={"validated_draft_hash": create["draft_hash"], "execution_mode": "new_run"},
    )
    assert new_run.status_code == 409
    assert new_run.json()["detail"] == "NEW_RUN_EXECUTION_NOT_ENABLED"
    stale = client.post(
        f"/pipeline-drafts/{draft_id}/execute",
        params={"project_root": project_root},
        json={"validated_draft_hash": "stale", "execution_mode": "rerun_child"},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"] == "VALIDATED_DRAFT_HASH_MISMATCH"


def test_execute_revalidates_current_draft_after_lock(tmp_path: Path) -> None:
    client = _client()
    run_id, project_root = _create_completed_run(client, tmp_path)
    create = _create_draft_from_first_model_node(client, project_root, run_id)
    draft_id = create["draft"]["draft_id"]
    validation = client.post(
        f"/pipeline-drafts/{draft_id}/validate",
        params={"project_root": project_root},
        json={"execution_mode": "rerun_child"},
    ).json()
    model = next(node for node in create["draft"]["graph"]["nodes"] if node["node_type"] == "model")
    next_covariance = "clustered" if model["params"].get("covariance") != "clustered" else "robust"
    patch = client.patch(
        f"/pipeline-drafts/{draft_id}",
        params={"project_root": project_root},
        json={
            "model_node_id": "model_1",
            "base_draft_hash": validation["validated_draft_hash"],
            "params": {**model["params"], "covariance": next_covariance},
        },
    )
    assert_status(patch, 200)

    execute = client.post(
        f"/pipeline-drafts/{draft_id}/execute",
        params={"project_root": project_root},
        json={
            "validated_draft_hash": validation["validated_draft_hash"],
            "execution_mode": "rerun_child",
        },
    )

    assert execute.status_code == 409
    assert execute.json()["detail"] == "VALIDATED_DRAFT_HASH_MISMATCH"
    assert not list((tmp_path / "runs").glob("*/executed_pipeline_draft.json"))


def test_execute_writes_snapshot_and_returns_deduped_on_retry(tmp_path: Path) -> None:
    post, parent, _ = _reviewed_draft(tmp_path)
    first = post("execute")
    assert_status(first, 200)
    body = first.json()
    assert body["execution_mode"] == "rerun_child"
    assert body["produced_lineage"]["rerun_from_run_id"] == parent.name
    assert (parent.parent / body["run_id"] / "executed_pipeline_draft.json").is_file()
    assert _wait_terminal(_client(), str(tmp_path), body["run_id"]) == "completed"
    second = post("execute")
    assert second.status_code == 200
    assert second.json()["run_id"] == body["run_id"]
    assert second.json()["deduped"] is True


def test_list_pipeline_drafts_endpoint(tmp_path: Path):
    client = _client()
    PipelineDraftStore(tmp_path).create(_make_draft("draft_aaaaaaaa"))
    resp = project_get(client, "/pipeline-drafts", tmp_path)
    assert_status(resp, 200)
    assert [d["draft_id"] for d in resp.json()["drafts"]] == ["draft_aaaaaaaa"]


def test_delete_pipeline_draft_endpoint(tmp_path: Path):
    client = _client()
    store = PipelineDraftStore(tmp_path)
    store.create(_make_draft("draft_aaaaaaaa"))
    resp = client.delete("/pipeline-drafts/draft_aaaaaaaa", params={"project_root": str(tmp_path)})
    assert_status(resp, 200)
    assert resp.json() == {
        "ok": True,
        "draft_id": "draft_aaaaaaaa",
        "upload_reclaimed": False,  # v1.6.8 F6: non-genesis draft -> no blob GC
    }
    assert not store._path("draft_aaaaaaaa").exists()


def test_delete_missing_draft_is_ok(tmp_path: Path):
    client = _client()
    resp = client.delete("/pipeline-drafts/draft_missing0", params={"project_root": str(tmp_path)})
    assert_status(resp, 200)
    assert resp.json()["ok"] is True
