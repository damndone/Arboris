"""The full editor saves a first-fit draft through the same rules as the wizard."""
from pathlib import Path

import pytest

from tests.test_pipeline_drafts_genesis import _mkproject, _upload, _validate, client
from workbench.engine.capabilities import build_capabilities

PANEL = Path(__file__).resolve().parents[1] / "examples/datasets/cs_did_staggered.csv"
ROLES = {"entity_col": "state", "time_col": "year", "did_mode": "cohort"}


@pytest.fixture
def first_fit(tmp_path):
    root = _mkproject(tmp_path)
    data = PANEL.read_bytes()
    upload = _upload(root, PANEL.name, data)
    query = {"project_root": root}
    created = client.post("/pipeline-drafts/genesis", params=query, json={
        "filename": PANEL.name, "upload_sha256": upload["sha256"],
        "columns": data.splitlines()[0].decode().split(",")}).json()
    draft_id = created["draft"]["draft_id"]
    url = f"/pipeline-drafts/{draft_id}"
    assert client.patch(url + "/nodes/table_1", params=query, json={"params": {"transpose": False}}).status_code == 200

    def wizard(params):
        return client.patch(url + "/nodes/model_1", params=query, json={"params": params})

    def editor(digest, params):
        return client.patch(url, params=query, json={"model_node_id": "model_1", "base_draft_hash": digest,
                                                     "params": params})

    def model():
        return next(node for node in client.get(url, params=query).json()["draft"]["graph"]["nodes"]
                    if node["node_type"] == "model")

    return wizard, editor, model, lambda: _validate(root, draft_id).json()


@pytest.mark.parametrize("family, cohort", [("did", "did_cohort_col"), ("cs_did", "cohort_col"), ("sa_did", "cohort_col")])
def test_a_did_without_covariates_saves_edits_and_stays_executable(first_fit, family, cohort):
    wizard, editor, model, validate = first_fit
    params = {"model_type": family, "y": "outcome", "x": [], **ROLES, cohort: "first_treated_year"}
    saved = wizard(params)
    assert saved.status_code == 200, saved.text
    assert validate()["executable"]
    digest = saved.json()["draft_hash"]
    edited = editor(digest, {**params, "x": ["policy_intensity"]})
    assert edited.status_code == 200, edited.text
    assert editor(digest, params).status_code == 409
    cleared = editor(edited.json()["draft_hash"], params)
    assert cleared.status_code == 200, cleared.text
    assert model()["params"] == params
    assert validate()["executable"]


SETTINGS = {"cs_control_group": "never", "cs_est_method": "dr", "cs_base_period": "universal", "cs_anticipation": 0}


@pytest.mark.parametrize("family, role, settings", [
    ("cs_did", {"cohort_col": "first_treated_year"}, SETTINGS), ("sa_did", {"cohort_col": "first_treated_year"}, SETTINGS),
    ("dcdh", {"treatment_path_col": "policy_intensity"}, {})])
def test_every_setting_the_wizard_sends_is_saved_with_the_cluster_column(first_fit, family, role, settings):
    wizard, _, model, _ = first_fit
    params = {"model_type": family, "y": "outcome", "x": [], "entity_col": "state", "time_col": "year", **role,
              **settings, "cs_cluster_var": "state"}
    saved = wizard(params)
    assert saved.status_code == 200, saved.text
    assert model()["params"] == params
    refused = wizard({**params, "cs_cluster_var": "invented"})
    assert refused.status_code == 422 and "INVALID_PARAM_OPTION" in refused.text


def test_a_family_without_a_cluster_setting_refuses_one(first_fit):
    wizard, *_ = first_fit
    refused = wizard({"model_type": "ols", "y": "outcome", "x": ["policy_intensity"], "cs_cluster_var": "state"})
    assert refused.status_code == 422 and "NON_EDITABLE_PARAM" in refused.text


def test_the_editor_replaces_every_field_and_keeps_the_same_refusals(first_fit):
    wizard, editor, model, validate = first_fit
    params = {"model_type": "ols", "y": "outcome", "x": ["policy_intensity"], "covariance": "robust"}
    digest = wizard(params).json()["draft_hash"]
    edited = editor(digest, {key: value for key, value in params.items() if key != "covariance"})
    assert edited.status_code == 200, edited.text
    assert "covariance" not in model()["params"]
    digest = edited.json()["draft_hash"]
    for wrong in ({"x": ["invented"]}, {"covariance": "made_up"}, {"undeclared": 1}, {"model_options_binding": {}}):
        assert editor(digest, {**params, **wrong}).status_code == 422, wrong
    assert "covariance" not in model()["params"]
    emptied = editor(digest, {**params, "x": []})
    assert emptied.status_code == 422 or not validate()["executable"]


def test_predictors_are_optional_exactly_where_the_family_declares_treatment_roles():
    entries = build_capabilities()["model_types"]
    optional = {entry["key"] for entry in entries for item in entry.get("params", ())
                if item["key"] == "x" and item["required"] is False}
    treated = {entry["key"] for entry in entries if any(role.startswith("treatment_") for role in entry.get("requires", ()))}
    assert treated == {"did", "cs_did", "sa_did", "dcdh"}
    assert optional == treated | {"linear_mixed_effects"}
