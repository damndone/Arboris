"""A submitted setting has a consumer, or the run refuses it before estimation."""
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from workbench.api import app
from workbench.artifacts import read_json
from workbench.cli_commands import CommandError, submit_run
from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
from workbench.engine.capabilities import registered_declared_model_types
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.run_request import FIELDS_BY_NAME, form_from_request
from workbench.survey import SurveyDesign

FIXTURES = Path(__file__).parent / "fixtures" / "survey"
SOURCE = FIXTURES / "design.csv"
DESIGN = {"survey_strata_col": "stratum", "survey_psu_col": "psu"}


def _run(tmp_path, **options):
    root = create_project(tmp_path, "settings").root
    arguments = {"mode": "auto", "model_type": "ols", "y": "y", "x": ["x1", "x2"], **options}
    result = run_workflow(root, [SOURCE], **arguments)
    return result["status"], root / "runs" / result["run_id"]


def test_legacy_rerun_preserves_numbers_but_cannot_add_an_ignored_design(tmp_path, monkeypatch):
    from test_v192_engine_versions import _rerun
    from workbench.contracts.model import result_versions
    from workbench.services.rerun_service import RerunServiceError

    with monkeypatch.context() as patch:
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", 1)
        status, original = _run(tmp_path, **DESIGN)
    assert status == "completed"
    path = "model_results/ols_1.json"
    before = read_json(original / path)
    assert "survey_design" not in before
    child = _rerun(original, {})
    after = read_json(child / path)
    for packet in (before, after):
        packet.pop("estimation_engine_versions", None)
    assert before == after
    assert "fit_policy_version" not in read_json(child / "run_inputs.json")["form"]
    with pytest.raises(RerunServiceError, match="survey_psu_col"):
        _rerun(original, {"survey_psu_col": "stratum"})


@pytest.mark.parametrize("case,fields", [
    ("strata", {"survey_strata_col": "stratum"}), ("psu", {"survey_psu_col": "psu"}), ("both", DESIGN),
])
def test_equal_weight_design_matches_r_survey_and_stata_svy(tmp_path, case, fields):
    status, run = _run(tmp_path, **fields)
    assert status == "completed", read_json(run / "errors.json")
    packet = read_json(run / "model_results" / "ols_1.json")
    design = packet["survey_design"]
    assert design["weight_column"] is None and design["equal_weights"]
    assert design["design_effect"] is None and design["design_effect_unavailable"]
    assert "Equal sampling weights" in (run / "reports/report.html").read_text()
    assert packet["fit_policy_version"] >= 2
    assert packet["covariance"] == "survey_design"
    inputs = read_json(run / "run_inputs.json")
    assert not inputs["form"]["covariance"]
    assert fields.keys() <= inputs["setting_use"].keys()
    for program in ("r", "stata"):
        rows = (FIXTURES / f"equal-{program}.txt").read_text().splitlines()
        matched = [line.split() for line in rows if line.split()[0] == case]
        assert len(matched) == 3
        for row, term in zip(matched, ("Intercept", "x1", "x2"), strict=True):
            assert design["inference_degf"] == int(row[2])
            detail = packet["coefficients"][term]
            actual = [detail[k] for k in ("estimate", "std_error", "p_value", "ci_lower", "ci_upper")]
            np.testing.assert_allclose(actual, np.asarray(row[3:], float), rtol=1e-11, atol=0)


@pytest.mark.parametrize("field,value,more", [
    ("survey_psu_col", "psu", {"model_type": "quantile_regression"}),
    ("survey_strata_col", "stratum", {"model_type": "ordinal_logit", "y": "psu"}),
    ("survey_replicate_weights", ["weight", "x2"], DESIGN),
    ("survey_replicate_weights", ["weight", "x2"], {**DESIGN, "survey_replicate_type": "bootstrap"}),
    ("survey_fpc_col", "fpc", {}), ("survey_df", "design_minus_p", {}),
    ("survey_subpop", "subpop == 1", {}), ("survey_weight_frame", "wrong", DESIGN),
    ("survey_lonely_psu", "average", {}), ("survey_replicate_type", "bootstrap", {}),
    ("iv_instruments", ["x2"], {}), ("iv_endog", ["x2"], {}),
    ("did_treat_col", "subpop", {}), ("did_treatment_path", "x2", {}), ("honest_did", True, {}),
    ("cs_est_method", "ipw", {}), ("cs_anticipation", 2, {}), ("cs_cluster_var", "psu", {}),
    ("prediction_cv_folds", 5, {}), ("prediction_shuffle", False, {}),
    ("prediction_group_column", "psu", {"prediction_model_type": "prediction_ridge", "prediction_data_structure": "iid"}),
    ("covariance", "clustered", {**DESIGN, "entity_col": "psu"}),
    ("analysis_weight", "weight", DESIGN), ("time_col", "absent", {}),
    ("entity_col", "absent", {}), ("survey_df", "wrong", {"model_type": "auto", **DESIGN}),
])
def test_inapplicable_requests_stop_before_any_estimator(tmp_path, monkeypatch, field, value, more):
    from workbench.engine.registry import MODEL_REGISTRY

    registered_declared_model_types()
    for handler in MODEL_REGISTRY.values():
        monkeypatch.setattr(handler, "fit", lambda *a, **kw: pytest.fail("Refuse unused settings before fitting"))
    status, run = _run(tmp_path, **more, **{field: value})
    assert status in {"failed", "blocked"}
    issues = read_json(run / "errors.json")["issues"]
    assert any(field in issue["message"] for issue in issues), issues
    assert not list((run / "model_results").glob("*.json"))


def test_unknown_mode_lists_allowed_modes_at_each_entry(tmp_path):
    project = create_project(tmp_path, "mode")
    values = {"mode": "mystery", "model_type": "ols", "y": "y", "x": "x1"}
    expected = "mode.*auto.*explicit.*import"
    with pytest.raises(ValueError, match=expected):
        form_from_request(values)
    with pytest.raises(ValueError, match=expected):
        run_workflow(project.root, [SOURCE], **{**values, "x": ["x1"]})
    with pytest.raises(CommandError, match=expected):
        submit_run(project.root, SOURCE, values)
    response = TestClient(app, base_url="http://127.0.0.1").post(
        "/runs", data={"project_root": str(project.root), **values},
        files={"file": ("design.csv", SOURCE.read_bytes(), "text/csv")})
    assert response.status_code == 422
    assert all(name in response.text for name in ("mode", "auto", "explicit", "import"))
    assert not list((project.root / "runs").glob("*/run_inputs.json"))


@pytest.mark.parametrize("key,bad", [
    ("prediction_cv_folds", "many"), ("prediction_final_holdout_fraction", "nan"),
    ("prediction_shuffle", "sometimes"), ("transpose", "typo"), ("cs_anticipation", "0.4"),
])
def test_unparseable_settings_never_turn_into_defaults(key, bad):
    with pytest.raises(ValueError, match=key):
        form_from_request({key: bad, "y": "y"})


def test_design_domain_is_a_closed_predicate_not_an_expression_evaluator():
    data = pd.read_csv(SOURCE)
    def mask(condition):
        return SurveyDesign(frame=data, weight="weight", strata="stratum", psu="psu", subpop=condition).subpop_mask()
    expected = data.subpop.eq(1) & (data.x1.ge(-1) | data.stratum.eq("h01"))
    np.testing.assert_array_equal(mask("subpop == 1 and (x1 >= -1 or stratum == 'h01')"), expected)
    for invalid in ("x1 + 1", "unknown > 0", "x1.mean() > 0", "1 == 1"):
        with pytest.raises(ValueError, match="survey_subpop"):
            mask(invalid)


def test_run_fields_have_a_named_consumer_or_a_named_refusal_for_every_family():
    from workbench.contracts.model.setting_use import setting_use

    samples = {
        "mode": "explicit", "model_type": "auto", "y": "y", "x": ["x1"], "sheet_name": "Data",
        "transpose": True, "imputation": {"method": "mice"}, "by_group": {"column": "stratum"},
        "entity_col": "psu", "time_col": "x2", "covariance": "hac", "prediction_model_type": "prediction_ridge",
        "prediction_cv_folds": 3, "prediction_sampling_method": "smote", "prediction_data_structure": "iid",
        "prediction_entity_column": "psu", "prediction_group_column": "stratum", "prediction_time_column": "x2",
        "prediction_final_holdout_fraction": 0.2, "prediction_shuffle": False, "frequency_weight": "weight",
        "analysis_weight": "weight", "sampling_weight": "weight", **DESIGN, "survey_fpc_col": "fpc",
        "survey_replicate_weights": ["r1", "r2"], "survey_replicate_type": "bootstrap", "survey_lonely_psu": "adjust",
        "survey_weight_frame": "longitudinal", "survey_subpop": "x1 > 0", "survey_df": "design_minus_p",
        "estimation_engine": "v2", "iv_endog": ["x2"], "iv_instruments": ["weight"], "did_mode": "status",
        "did_cohort_col": "x2", "did_treat_col": "subpop", "did_post_col": "x2", "did_status_col": "subpop",
        "did_treatment_path": "subpop", "cs_control_group": "not_yet", "cs_est_method": "ipw",
        "cs_base_period": "universal", "cs_cluster_var": "psu", "cs_anticipation": 1, "honest_did": True,
        "focal_x": ["x1"], "model_options": {"maxiter": 80}, "labels": {"variable_labels": {"x1": "Input"}},
        "statistical_tests": {"reference_means": {"x1": 0.0}},
    }
    assert samples.keys() == FIELDS_BY_NAME.keys(), "Add a non-default example for every new run setting"
    families = set(MODEL_FAMILY_CONTRACTS) | set(registered_declared_model_types())
    defaults = {name: field.default for name, field in FIELDS_BY_NAME.items()}
    for family in sorted(families):
        setting_use(family, defaults)
        for key, value in samples.items():
            options = {key: value}
            if key.startswith("survey_") or key == "sampling_weight":
                options = {**DESIGN, **options}
            if key == "survey_replicate_weights":
                options["survey_replicate_type"] = "provided"
            if key == "survey_weight_frame":
                options["sampling_weight"] = "weight"
            if key.startswith("prediction_"):
                options.setdefault("prediction_model_type", "prediction_ridge")
                options.setdefault("prediction_data_structure", "iid")
            if key in ("did_treat_col", "did_post_col"):
                options["did_mode"] = "two_by_two"
            if key == "did_status_col":
                options["did_mode"] = "status"
            try:
                uses = setting_use(family, options)
            except ValueError as exc:
                assert key in str(exc), (family, key, exc)
            else:
                assert uses.get(key), (family, key, uses)
                contract = MODEL_FAMILY_CONTRACTS.get(family)
                if key.startswith("survey_"):
                    assert contract and contract.survey_glm_family
                if key.endswith("_weight"):
                    assert contract and key.removesuffix("_weight") in contract.allows_weights
                if key == "covariance":
                    assert contract and contract.allows_covariance
                if key.startswith("iv_"):
                    assert contract and key in contract.required_column_lists


def test_cli_refuses_unused_design_and_executes_equal_weights(tmp_path):
    project = create_project(tmp_path, "cli")
    form = {"y": "y", "x": "x1,x2", **DESIGN}
    run_id, status = submit_run(project.root, SOURCE, {**form, "model_type": "quantile_regression"})
    assert status in {"failed", "blocked"}
    issue = read_json(project.root / "runs" / run_id / "errors.json")["issues"][-1]
    assert all(key in issue["message"] for key in DESIGN)
    run_id, status = submit_run(project.root, SOURCE, {**form, "model_type": "ols"})
    assert status == "completed"
    packet = read_json(project.root / "runs" / run_id / "model_results/ols_1.json")
    assert packet["survey_design"]["inference_degf"] == 8


def test_workflow_validation_and_execution_share_the_design_check(tmp_path):
    from tests.test_workflow_runtime import _compile, _uploaded_source
    from tests.workflow_fixtures import workflow_step
    from workbench.contracts.workflow.validation import OperationValidationError, validate_model_genesis_spec
    from workbench.services.workflow import execute_workflow

    spec = {"model_family": "ols", "branches": [{"branch_id": "main", "outcome": "y", "predictors": ["x1", "x2"]}],
            **DESIGN}
    with pytest.raises(OperationValidationError, match="survey_strata_col"):
        validate_model_genesis_spec({**spec, "model_family": "quantile_regression"})
    with pytest.raises(OperationValidationError, match="survey_replicate_weights"):
        validate_model_genesis_spec({**spec, "survey_replicate_weights": ["weight", "x2"]})
    with pytest.raises(OperationValidationError, match="covariance"):
        validate_model_genesis_spec({**spec, "covariance": "robust"})
    data = pd.read_csv(SOURCE)
    project, run_id, source, _ = _uploaded_source(tmp_path, data, filename=SOURCE.name)
    plan = [workflow_step("models", "model.genesis", spec)]
    draft = _compile((run_id, source), data, workflow_id="equal-design", steps=plan)
    state = execute_workflow(project, draft)
    assert state.status == "completed", state.to_dict()
    [branch] = state.steps["models"].model_branches
    run = project / "runs" / branch["run_id"]
    assert read_json(run / "model_results/ols_1.json")["survey_design"]["inference_degf"] == 8
    assert DESIGN.keys() <= read_json(run / "run_inputs.json")["setting_use"].keys()


def test_invalid_suboptions_are_named(tmp_path):
    with pytest.raises(ValueError, match="statistical_tests.*unknown"):
        _run(tmp_path, statistical_tests={"unknown": True})


def test_default_options_are_harmless_when_no_design_or_did_is_requested(tmp_path):
    status, run = _run(tmp_path, mode="explicit", survey_df="design", survey_lonely_psu="fail",
                       did_mode="cohort", cs_est_method="dr", cs_control_group="never", cs_base_period="varying")
    assert status == "completed", read_json(run / "errors.json")
    assert "survey_design" not in read_json(run / "model_results/ols_1.json")


def test_import_rejects_estimation_only_settings(tmp_path):
    with pytest.raises(ValueError, match="survey_strata_col"):
        _run(tmp_path, mode="import", model_type="auto", y="", x=[], **DESIGN)


@pytest.mark.parametrize("method", [{"method": "mystery"}, {"method": "mice", "unused": True}])
def test_declared_imputation_has_to_execute(method, tmp_path):
    with pytest.raises(ValueError, match="imputation"):
        _run(tmp_path, imputation=method)


def test_mi_under_an_equal_weight_design_is_refused_before_imputation(tmp_path):
    status, run = _run(tmp_path, imputation={"method": "mice", "m": 3}, **DESIGN)
    assert status in {"failed", "blocked"}
    assert read_json(run / "errors.json")["issues"][-1]["code"] == "MI_WITH_SURVEY_DESIGN"
    assert not (run / "imputation_summary.json").exists()


def test_batch_rejects_unknown_mode_before_saving_any_inputs(tmp_path):
    project = create_project(tmp_path, "batch")
    client = TestClient(app, base_url="http://127.0.0.1")
    response = client.post("/runs/batch", data={"project_root": str(project.root), "mode": "wrong",
                                                "y_list": "y", "x": "x1"},
                           files={"file": ("design.csv", SOURCE.read_bytes(), "text/csv")})
    assert response.status_code == 422 and "mode" in response.text
    assert not list((project.root / "runs").glob("*/run_inputs.json"))


def test_settings_in_a_domain_with_an_empty_sample_are_explained(tmp_path):
    status, run = _run(tmp_path, survey_subpop="subpop > 10", **DESIGN)
    assert status in {"failed", "blocked"}
    assert "survey_subpop" in read_json(run / "errors.json")["issues"][-1]["message"]


def test_unrecognized_options_in_a_form_stay_named(tmp_path):
    project = create_project(tmp_path, "unknown")
    client = TestClient(app, base_url="http://127.0.0.1")
    response = client.post("/runs", data={"project_root": str(project.root), "y": "y", "x": "x1",
                                          "survey_stratum": "stratum"},
                           files={"file": ("design.csv", SOURCE.read_bytes(), "text/csv")})
    assert response.status_code == 422 and "survey_stratum" in response.text


@pytest.mark.parametrize("family,options,words", [
    ("ordinal_logit", '{"maxiter":1}', ("ORDINAL_MAXITER_INVALID", "maxiter", "50", "5000")),
    ("multinomial_logit", '{"maxiter":5001}', ("MULTINOMIAL_MAXITER_INVALID", "maxiter", "50", "5000")),
    ("ordinal_logit", '{"optimizer":["private-input"]}', ("optimizer", "bfgs", "lbfgs")),
    ("ordinal_logit", '{"link":"private-input"}', ("link", "logit", "probit")),
    ("ordinal_logit", '{"outcome_order":["x","x","private-input"]}', ("outcome_order", "unique")),
    ("multinomial_logit", '{"base_category":["private-input"]}', ("base_category", "label")),
    ("ordinal_logit", '{"private-input":true}', ("MODEL_OPTIONS_UNKNOWN_FIELD",)),
])
def test_bad_options_show_fixed_instructions_without_echoing_user_input(tmp_path, family, options, words):
    root = create_project(tmp_path, "choices").root
    response = TestClient(app, base_url="http://127.0.0.1").post(
        "/runs", data={"project_root": str(root), "model_type": family,
                       "mode": "auto", "model_options": options, "y": "y", "x": "x1"},
        files={"file": ("design.csv", SOURCE.read_bytes(), "text/csv")})
    assert response.status_code == 422
    assert "private-input" not in response.text
    assert all(word in response.json()["detail"] for word in words), "Show the allowed settings, not the rejected values"
    assert not list((root / "runs").glob("*/run_inputs.json"))


@pytest.mark.parametrize("family,field", [
    ("ordinal_logit", "survey_psu_col"), ("logit", "frequency_weight"),
    ("probit", "analysis_weight"), ("quantile_regression", "sampling_weight"),
])
def test_unsupported_design_fields_are_named_in_the_project_map(tmp_path, family, field):
    from workbench.lineage.upload_store import store_upload_bytes
    from workbench.services.draft_materialization import create_genesis_draft

    root = create_project(tmp_path, "draft").root
    digest = store_upload_bytes(root, SOURCE.read_bytes(), filename="design.csv")
    draft = create_genesis_draft(root, upload_sha256=digest, filename="design.csv", sheet_names=(),
                                 columns=("y", "x1", "weight")).draft
    client = TestClient(app, base_url="http://127.0.0.1")
    url = f"/pipeline-drafts/{draft['draft_id']}/nodes/model_1"
    response = client.patch(url, params={"project_root": str(root)}, json={"params": {
        "model_type": family, "y": "y", "x": ["x1"], field: "weight", "private-input": True}})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert field in detail and "remove" in detail.lower(), "Name the unsupported design setting in the draft"
    assert "private-input" not in detail

@pytest.mark.parametrize("overrides", [
    {"model_type": "logit"}, {"model_type": "probit"}, {"model_type": "poisson"},
    {"survey_psu_col": "cluster"}, {"survey_strata_col": "region"}, {**DESIGN, "sampling_weight": "w"},
])
def test_rerun_rebinds_only_the_previous_system_default(overrides):
    from copy import deepcopy

    from workbench.contracts.model.result_versions import FIT_POLICY_KEY
    from workbench.services.rerun_service import RerunSubmissionRequest
    from workbench.services.run_service import _prepare_form, prepare_rerun

    def inputs_for(**settings):
        submitted = _prepare_form({"model_type": "ols", "y": "y", "x": "dose", **settings},
                                  None, None, {}, new_analysis=True)
        return {"form": submitted.form, **submitted.evidence}

    def child(parent, **settings):
        request = RerunSubmissionRequest("parent", "model:ols_1", settings)
        preview = prepare_rerun(parent, request, reviewing=True)
        run = prepare_rerun(parent, request)
        assert preview == run
        return run

    parent = inputs_for()
    saved = deepcopy(parent)
    assert parent["form"]["covariance"] == "hc3"
    same = child(parent, x="income")
    assert same.form["covariance"] == "hc3" and not same.evidence["contract_summary"]["covariance_explicit"]
    changed = child(parent, **overrides)
    assert not changed.form.get("covariance"), "Bind the new variance owner without inheriting the old model's default"
    assert not changed.evidence["contract_summary"]["covariance_explicit"]
    assert changed.form[FIT_POLICY_KEY] == parent["form"][FIT_POLICY_KEY]
    assert saved == parent
    for original, options in (
        (inputs_for(covariance="hc3"), overrides),
        (parent, dict(overrides, covariance="hc3")),
        ({**parent, "contract_summary": {}}, overrides),
        ({**parent, "contract_summary": {**parent["contract_summary"], "covariance": "other"}}, overrides),
    ):
        explicit = child(original, **options)
        assert explicit.form["covariance"] == "hc3" and explicit.evidence["contract_summary"]["covariance_explicit"]
    assert child(parent, model_options={"covariance": "robust"}).form["covariance"] == "robust"
    del parent["form"][FIT_POLICY_KEY]
    assert child(parent).form["covariance"] == "hc3"


def test_incomplete_optional_prediction_names_its_refusal_without_discarding_the_fit(tmp_path):
    status, root = _run(tmp_path, prediction_model_type="prediction_ridge", prediction_cv_folds=3)
    assert status == "completed", "Separate the primary estimator from an explicitly refused prediction task"
    assert (root / "model_results/ols_1.json").is_file()
    assert not (root / "prediction_results").exists()
    issues = read_json(root / "errors.json")["issues"]
    refusals = [issue for issue in issues if issue["code"] == "PREDICTION_DATA_STRUCTURE_UNKNOWN"]
    assert len(refusals) == 1
    assert refusals[0]["is_user_action_required"], "Surface a refused side operation beside the completed fit"
    record = read_json(root / "run_inputs.json")["setting_use"]
    for key in ("prediction_model_type", "prediction_cv_folds"):
        assert "refus" in record[key].lower() and key in refusals[0]["message"]
    assert "prediction_data_structure" in refusals[0]["message"]
    assert record["model_type"] == "model selection"


@pytest.mark.parametrize("fields", [
    {"model_type": "prediction_ridge"},
    {"prediction_model_type": "prediction_ridge", "prediction_data_structure": "mystery"},
    {"prediction_model_type": "prediction_ridge", "prediction_group_column": "stratum", "prediction_data_structure": "iid"},
    {"prediction_model_type": "prediction_ridge", **DESIGN},
])
def test_invalid_primary_prediction_or_conflicting_request_still_blocks(tmp_path, fields):
    status, root = _run(tmp_path, **fields)
    assert status in {"failed", "blocked"}
    assert not list((root / "model_results").glob("*.json"))
    assert not (root / "prediction_results").exists()
    assert any("prediction" in i["message"].lower() for i in read_json(root / "errors.json")["issues"])
