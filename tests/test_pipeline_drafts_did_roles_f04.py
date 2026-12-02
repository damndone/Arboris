from pathlib import Path

import pytest

from workbench.agent.genesis_upload import candidate
from tests.test_pipeline_drafts_genesis import _mkproject, _upload, _validate, client


@pytest.mark.parametrize("family", ["did", "cs_did", "sa_did", "ols"])
def test_selected_panel_first_fit_and_hash_guarded_editor(tmp_path, family):
    root = _mkproject(tmp_path)
    csv = Path(__file__).resolve().parents[1] / "examples/datasets/cs_did_staggered.csv"
    data = csv.read_bytes()
    columns = data.splitlines()[0].decode().split(",")
    upload = _upload(root, csv.name, data)
    query = {"project_root": root}
    created = client.post("/pipeline-drafts/genesis", params=query,
                          json={"filename": csv.name, "upload_sha256": upload["sha256"], "columns": columns}).json()
    draft_id = created["draft"]["draft_id"]
    url = f"/pipeline-drafts/{draft_id}"
    assert client.patch(url + "/nodes/table_1", params=query, json={"params": {"transpose": False}}).status_code == 200
    params = {"model_type": family, "y": "outcome", "x": []}
    if family != "ols":
        params.update(entity_col="state", time_col="year", did_mode="cohort")
        params["did_cohort_col" if family == "did" else "cohort_col"] = "first_treated_year"
    first = client.patch(url + "/nodes/model_1", params=query, json={"params": params})
    assert first.status_code == 200, first.text
    assert _validate(root, draft_id).json()["executable"] == (family != "ols")
    if family == "ols":
        return
    def edit(digest, predictors):
        return client.patch(url, params=query, json={"model_node_id": "model_1", "base_draft_hash": digest,
                                                     "params": {**params, "x": predictors}})
    saved = edit(first.json()["draft_hash"], ["policy_intensity"])
    assert saved.status_code == 200, saved.text
    assert edit(first.json()["draft_hash"], []).status_code == 409
    cleared = edit(saved.json()["draft_hash"], [])
    assert cleared.status_code == 200, cleared.text
    assert edit(cleared.json()["draft_hash"], ["invented"]).status_code == 422
    read = client.get(url, params=query).json()
    model = next(n for n in read["draft"]["graph"]["nodes"] if n["node_type"] == "model")
    assert model["params"] == params
    assert _validate(root, draft_id).json()["executable"]
    candidate_draft, _ = candidate(Path(root), {"draft_id": draft_id, "draft_hash": read["draft_hash"]}, params)
    agent_model = next(n for n in candidate_draft["graph"]["nodes"] if n["node_type"] == "model")
    assert agent_model["params"]["x"] == []
