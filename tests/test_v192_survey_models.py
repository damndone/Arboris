"""Nonlinear sampling designs use the declared link and the actual weighted fit."""
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy import stats

from workbench.engine.stages.estimation_survey import _survey_estimator_for
from workbench.survey import SurveyDesign
from workbench.survey.engine import estimate_with_design

BASE = Path(__file__).parent / "fixtures" / "survey"
MODELS = {"logit": "chosen", "probit": "chosen", "poisson": "visits"}
DESIGN = {"survey_strata_col": "stratum", "survey_psu_col": "psu", "sampling_weight": "weight"}


def _data():
    return pd.read_csv(BASE / "glm.csv", float_precision="round_trip")


def test_probit_uses_its_own_score_and_observed_information():
    frame = _data()
    design = SurveyDesign(frame=frame, weight="weight", strata="stratum", psu="psu")
    estimator = _survey_estimator_for("probit", "chosen", ["x1", "x2"])
    fit = estimate_with_design(design, estimator, method="linearization")
    matrix = np.column_stack((np.ones(len(frame)), frame.x1, frame.x2))
    index = matrix @ np.array(list(fit.estimates.values()))
    sign = 2 * frame.chosen.to_numpy() - 1
    ratio = stats.norm.pdf(index) / stats.norm.cdf(sign * index)
    w = design.weights
    score = matrix * (w * sign * ratio)[:, None]
    information = (matrix.T * (w * ratio * (ratio + sign * index))) @ matrix
    assert np.max(np.abs(score.sum(axis=0))) / w.sum() < 1e-11, "Solve the probit score, not the logit score"
    influence = np.vstack(list(estimator.influence(frame, w).values()))
    np.testing.assert_allclose(influence, np.linalg.solve(information, score.T), rtol=1e-11, atol=1e-14)

LONELY = ("remove", "certainty", "adjust", "average")
REPLICATES = ("brr", "jackknife", "provided", "bootstrap")
CASES = ("full", "equal", "strata", "psu", "domain", "fpc", *LONELY, *REPLICATES)
GRID = [(case, model) for case in CASES for model in MODELS] + [("exposure", "poisson")]


def _settings(case):
    data = _data()
    design = dict(DESIGN)
    if case == "equal":
        design.pop("sampling_weight")
    if case == "strata":
        design.pop("survey_psu_col")
    if case == "psu":
        design.pop("survey_strata_col")
    if case == "domain":
        design["survey_subpop"] = "subpop == 1"
    if case == "fpc":
        design["survey_fpc_col"] = "fpc"
    if case in LONELY:
        data = data[data.psu.ne(data.psu.iloc[-1])]
        design["survey_lonely_psu"] = case
    if case in REPLICATES:
        design["survey_replicate_type"] = case
        if case == "provided":
            design["survey_replicate_weights"] = list(data.filter(regex="^rw").columns)
    return data, design


def _fit(case, model):
    from workbench.survey.adapters import build_design_from_artifacts

    data, settings = _settings(case)
    estimator = _survey_estimator_for(model, MODELS[model], ["x1", "x2"],
                                      exposure="duration" if case == "exposure" else None)
    design = build_design_from_artifacts(data, {"_" + k: v for k, v in settings.items()})
    return estimate_with_design(design, estimator, method="replicate" if case in REPLICATES else "linearization")


def _reference(program, case, model):
    rows = [line.split() for line in (BASE / f"glm-{program}.txt").read_text().splitlines()]
    values = np.asarray([row[3:] for row in rows if row[:2] == [case, model]], float)
    assert values.shape == (3, 6)
    return values


def _numbers(fit):
    return np.array([[fit.inference_degf, fit.estimates[t], fit.standard_errors[t],
                      2 * stats.t.sf(abs(fit.estimates[t] / fit.standard_errors[t]), fit.inference_degf),
                      fit.ci_lower[t], fit.ci_upper[t]] for t in fit.terms])


def _assert_inference(actual, expected):
    np.testing.assert_array_equal(actual[:, 0], expected[:, 0])
    np.testing.assert_allclose(actual[:, 1:3], expected[:, 1:3], rtol=1e-10, atol=0)
    np.testing.assert_allclose(actual[:, 3:], expected[:, 3:], rtol=1e-8, atol=0)


@pytest.mark.parametrize("case,model", GRID)
def test_same_design_and_refits_reach_r_and_stata_score_solutions(case, model):
    from dataclasses import replace

    fit = _fit(case, model)
    for program, convention in (("r", "design_minus_p"), ("stata", "design")):
        checked = _reference("checked-" + program, case, model)
        _assert_inference(_numbers(replace(fit, df_convention=convention)), checked)
        native = _reference(program, case, model)
        df, b, se = native.T[:3]
        np.testing.assert_array_equal(df, checked[:, 0])
        np.testing.assert_allclose(native[:, 3], 2 * stats.t.sf(abs(b/se), df), rtol=1e-10, atol=0)
        np.testing.assert_allclose(native[:, 4:].T, b + stats.t.ppf([[.025], [.975]], df)*se, rtol=1e-8, atol=0)
        if model == "probit" and program == "r" and case not in REPLICATES:
            observed = _reference("r", case, "observed")
            np.testing.assert_array_equal(native[:, 1], observed[:, 1])
            assert np.max(abs(native[:, 2]-observed[:, 2])) > 1e-5


def _run(tmp_path, model, *, data=None, x=None, y=None, case="full", **options):
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    frame, design = _settings(case)
    if data is not None:
        frame = data
    if case == "exposure":
        frame = frame.rename(columns={"duration": "exposure"})
        x = ["x1", "x2", "exposure"]
    root = create_project(tmp_path, "survey").root
    source = tmp_path / "input.csv"
    frame.to_csv(source, index=False)
    result = run_workflow(root, [source], mode="auto", y=y or MODELS[model], x=x or ["x1", "x2"],
                          model_type=model, **{**design, **options})
    return result["status"], root / "runs" / result["run_id"]


def _packet(tmp_path, model, **options):
    from workbench.artifacts import read_json

    status, root = _run(tmp_path, model, **options)
    assert status == "completed", read_json(root / "errors.json")
    packet = read_json(root / f"model_results/{model}_1.json")
    return root, packet


@pytest.mark.parametrize("case,model", [(c,m) for c in ("full", "domain", "equal", "brr") for m in MODELS]
                         + [("exposure", "poisson")])
def test_product_uses_the_design_and_never_leaks_an_ordinary_fit(tmp_path, case, model):
    from workbench.artifacts import read_json

    root, packet = _packet(tmp_path, model, case=case)
    design = packet["survey_design"]
    assert packet["fit_policy_version"] >= 2 and design["link"] == ("log" if model=="poisson" else model)
    assert design["n_obs"] == 80 and design["equal_weights"] == (case=="equal")
    if case=="exposure":
        assert packet["exposure_col"] == "exposure" and packet["model_type"] == "poisson_rate"
    kernel = read_json(root / f"model_results/inference_kernels/{model}_1.json")
    assert kernel["weights"] == "sampling" and kernel["loglik"] is None
    assert kernel["reference_distribution"] == "t" and kernel["df_resid"] == design["inference_degf"]
    assert kernel["covariance_estimator"] == packet["covariance_estimator"]
    assert packet["covariance"] == "survey_design"
    coefficients = packet["coefficients"]
    assert list(coefficients) == ["Intercept", "x1", "x2"]
    values = np.array([[design["inference_degf"], *(row[k] for k in ("estimate", "std_error", "p_value", "ci_lower", "ci_upper"))]
                       for row in coefficients.values()])
    _assert_inference(values, _reference("checked-stata", case, model))
    np.testing.assert_array_equal(kernel["params"], values[:, 1])
    np.testing.assert_allclose(np.sqrt(np.diag(kernel["vcov"])), values[:, 2], rtol=1e-14, atol=0)
    assert not any(k in packet for k in ("llf", "pseudo_r2", "aic", "bic", "marginal_effects"))
    assert not (root / f"model_results/checks_{model}_1.json").exists()
    diagnostics = read_json(root / f"model_results/diagnostics_{model}_1.json")
    assert diagnostics["status"] == "unavailable" and "design" in diagnostics["residual_diagnostics_withheld"]
    if model == "logit":
        assert packet["odds_ratios"]["x1"]["odds_ratio"] == pytest.approx(np.exp(values[1, 1]), rel=1e-12)
    if model == "poisson":
        irr = packet["irr"]["x1"]
        for k, value in zip(("irr", "irr_ci_lower", "irr_ci_upper"), values[1,[1,4,5]], strict=True):
            assert irr[k] == coefficients["x1"][k] == pytest.approx(np.exp(value), rel=1e-12)
    if model == "probit":
        assert "odds_ratios" not in packet
        if case not in REPLICATES:
            assert design["information"] == "observed"
        else:
            assert design["replicates_succeeded"] == design["replicates_attempted"]
    html = (root / "reports/report.html").read_text()
    assert "Design-based" in html and "survey" in html.lower()



@pytest.mark.parametrize("model", MODELS)
def test_joint_tests_exports_reports_and_legacy_reruns_use_one_fit(tmp_path, monkeypatch, model):
    from test_v192_engine_versions import _rerun
    from workbench.artifacts import read_json
    from workbench.contracts.model import result_versions
    from workbench.postestimation import wald_test
    from workbench.report_view_model import build_regression_table, regression_table_export_rows
    from workbench.script_export.builder import build_script_plan
    from workbench.script_export.plan import ScriptExportRefusal

    (tmp_path / "old").mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", 1)
        original, before = _packet(tmp_path / "old", model)
    assert "survey_design" not in before
    child = _rerun(original, {})
    after = read_json(child / f"model_results/{model}_1.json")
    for packet in (before, after):
        packet.pop("estimation_engine_versions", None)
    assert before == after
    root, current = _packet(tmp_path, model, survey_df="design_minus_p")
    assert current["coefficients"] != before["coefficients"]
    kernel = read_json(root / f"model_results/inference_kernels/{model}_1.json")
    test = wald_test(kernel, [{"terms": {"x1": 1}, "value": 0}])
    assert test["df_den"] == 6
    assert test["p_value"] == pytest.approx(_reference("checked-r", "full", model)[1,3], rel=1e-10)
    rows = regression_table_export_rows(build_regression_table([(current["model_id"], current)]))
    assert "weight=weight" in str(rows) and "t df=6" in str(rows)
    try:
        plan = build_script_plan(root.parent.parent, root.name, f"model:{model}_1").plan
    except ScriptExportRefusal as exc:
        assert "survey" in str(exc).lower() or "sampling" in str(exc).lower()
    else:
        from workbench.script_export.exporters import generalized_capability
        assert plan.steps[-1].parameters["weights"]["kind"] == "sampling"
        assert "survey" in generalized_capability(plan.steps[-1]).lower()
    corrected = _rerun(root, {})
    again = read_json(corrected / f"model_results/{model}_1.json")
    assert again["survey_design"] == current["survey_design"] and again["coefficients"] == current["coefficients"]


@pytest.mark.parametrize("model", MODELS)
def test_groups_are_subpopulations_and_share_the_original_design(tmp_path, model):
    from workbench.artifacts import read_json

    rng = np.random.default_rng(8400)
    d = pd.concat([_data()] * 8, ignore_index=True)
    d["zone"] = np.repeat(["east", "west"], len(d)//2)
    d["x1"] += rng.normal(0, .07, len(d))
    status, root = _run(tmp_path, model, data=d, by_group={"column": "zone"})
    assert status == "completed", read_json(root / "errors.json")
    collection = read_json(root / "model_results/collections/by_group.json")
    assert len(collection["members"]) == 2
    for member in collection["members"]:
        packet = read_json(root / member["result_ref"])
        assert packet["nobs_subpopulation"] == 320 and packet["nobs"] == 640
        assert packet["survey_design"]["inference_degf"] == 8
        ref = SurveyDesign(d, weight="weight", strata="stratum", psu="psu", subpop=f"zone == {member['key']!r}")
        fit = estimate_with_design(ref, _survey_estimator_for(model, MODELS[model], ["x1", "x2"]), method="linearization")
        assert packet["coefficients"]["x1"]["std_error"] == pytest.approx(fit.standard_errors["x1"], rel=1e-11)
    differences = read_json(root / "model_results/collections/by_group_differences.json")
    assert differences["status"] == "estimated"
    assert all(test["status"] == "estimated" for test in differences["tests"])


@pytest.mark.parametrize("model", MODELS)
def test_all_replicate_failures_name_the_offending_weight_and_regressor(tmp_path, model):
    from workbench.artifacts import read_json

    data = _data()
    data["rare"] = (data.psu == data.psu.iloc[0]).astype(int)
    data.loc[data.rare.eq(1), "chosen"] = [1, 0, 1, 0, 1]
    data["bad_draw"] = data.weight.where(data.rare.eq(0), 0)
    status, root = _run(tmp_path, model, data=data, x=["x1", "rare"], survey_replicate_type="provided",
                        survey_replicate_weights=["rw1", "bad_draw", "rw2"])
    assert status in ("blocked", "failed")
    message = str(read_json(root / "errors.json")["issues"])
    assert "bad_draw" in message and "rare" in message and "linearization" in message


@pytest.mark.parametrize("case,field", [
    ("empty", "chosen"), ("collinear", "duplicate"), ("blank", "psu"), ("constant", "x1"),
    ("separation", "x1"), ("zero", "weight"), ("negative", "weight"), ("missing", "not_a_psu"),
    ("negative_replicate", "rw1"), ("repeat", "rw1"), ("infinite", "x1"), ("missing_weight", "weight"),
    ("fractional", "visits"), ("invalid_binary", "chosen"), ("single", "h08"), ("few", "survey_df"),
])
def test_bad_samples_stop_with_the_reason_and_name(tmp_path, case, field):
    from workbench.artifacts import read_json

    data = _data()
    options = {}
    model = "logit"
    if case == "empty":
        data["chosen"] = np.nan
    if case == "collinear":
        data["duplicate"] = 2 * data.x1 + 1
        options["x"] = ["x1", "duplicate"]
    if case == "blank":
        data.loc[0, "psu"] = " "
    if case == "constant":
        data["x1"] = 1.0
    if case == "separation":
        data["x1"] = 2*data.chosen - 1
    if case == "zero":
        data["weight"] = 0
    if case == "negative":
        data.loc[0, "weight"] = -1
    if case == "missing":
        options["survey_psu_col"] = field
    if case == "negative_replicate":
        data.loc[0, "rw1"] = -1.0
        options.update(survey_replicate_type="provided", survey_replicate_weights=["rw1", "rw2"])
    if case == "repeat":
        options.update(survey_replicate_type="provided", survey_replicate_weights=["rw1", "rw1"])
    if case == "infinite":
        data.loc[0, "x1"] = np.inf
    if case == "missing_weight":
        data.loc[0, "weight"] = np.nan
    if case == "fractional":
        model = "poisson"
        data["visits"] = data.visits + 1e-7
    if case == "invalid_binary":
        data.loc[0, "chosen"] = 2
    if case == "single":
        data = data.iloc[:-5]
    if case == "few":
        data["psu"] = np.arange(len(data)) % 2
        data["stratum"] = 1
        options["survey_df"] = "design_minus_p"
    status, root = _run(tmp_path, model, data=data, **options)
    assert status in ("failed", "blocked"), f"Do not silently fit {case}"
    assert field in str(read_json(root / "errors.json")["issues"])
    assert not (root / f"model_results/{model}_1.json").exists()



@pytest.mark.parametrize("model", MODELS)
def test_project_map_and_agent_operation_executes_the_saved_design(tmp_path, model):
    from tests.test_workflow_runtime import _compile, _uploaded_source
    from tests.workflow_fixtures import workflow_step
    from workbench.artifacts import read_json
    from workbench.services.workflow import execute_workflow

    data = _data()
    project, run_id, source, _ = _uploaded_source(tmp_path, data, filename="glm.csv")
    spec = {"model_family": model, "branches": [{"branch_id": "main", "outcome": MODELS[model],
             "predictors": ["x1", "x2"]}], **DESIGN}
    steps = [workflow_step("models", "model.genesis", spec)]
    draft = _compile((run_id, source), data, workflow_id="weighted-design", steps=steps)
    state = execute_workflow(project, draft)
    assert state.status == "completed", state.to_dict()
    [branch] = state.steps["models"].model_branches
    root = project / "runs" / branch["run_id"]
    packet = read_json(root / "model_results" / f"{model}_1.json")
    assert packet["weights"]["executed"] and packet["survey_design"]["weight_column"] == "weight"
    assert packet["coefficients"]["x1"]["std_error"] == pytest.approx(_reference("checked-stata", "full", model)[1, 2], rel=1e-10)
    assert DESIGN.keys() <= read_json(root / "run_inputs.json")["setting_use"].keys()


@pytest.mark.parametrize("model", MODELS)
def test_rescaled_predictors_and_weights_leave_inference_unchanged(tmp_path, model):
    data = _data()
    data["x1"] = data.x1 * 1e10 + 1e14
    data["x2"] = data.x2 * 1e-12
    data["weight"] = data.weight * 1e-6
    _, packet = _packet(tmp_path, model, data=data)
    for i, scale in enumerate([1e10, 1e-12], 1):
        row = packet["coefficients"][f"x{i}"]
        actual = np.array([row[key] * scale for key in ("estimate", "std_error")])
        np.testing.assert_allclose(actual, _reference("checked-stata", "full", model)[i, 1:3], rtol=1e-10, atol=0)


@pytest.mark.parametrize("model", MODELS)
def test_design_preserves_categorical_contrasts_and_complete_sample(tmp_path, model):
    data = _data()
    data["category"] = np.where(data.subpop == 1, "treated", "control")
    data.loc[0, "x1"] = np.nan
    _, packet = _packet(tmp_path, model, data=data, x=["category", "x1"])
    assert packet["nobs"] == 79 and packet["survey_design"]["n_obs"] == 79
    contrast, = [k for k in packet["coefficients"] if "treated" in k]
    ref = SurveyDesign(data.iloc[1:], weight="weight", strata="stratum", psu="psu")
    fit = estimate_with_design(ref, _survey_estimator_for(model, MODELS[model], ["subpop", "x1"]), method="linearization")
    assert packet["coefficients"][contrast]["estimate"] == pytest.approx(fit.estimates["subpop"], rel=1e-10)


@pytest.mark.parametrize("model", MODELS)
def test_multiple_imputation_refuses_design_before_any_model(tmp_path, model):
    from workbench.artifacts import read_json

    data = _data()
    data.loc[0, "x1"] = np.nan
    status, root = _run(tmp_path, model, data=data, imputation={"method": "mice", "m": 3})
    assert status in {"failed", "blocked"}
    assert "MI_WITH_SURVEY_DESIGN" in str(read_json(root / "errors.json"))
    assert read_json(root / "errors.json")["issues"][0]["severity"] == "BLOCKER"
    assert not list((root / "model_results").glob("*.json"))



@pytest.mark.parametrize("model", MODELS)
def test_linearization_solves_once_and_uses_the_model_sample(tmp_path, model, monkeypatch):
    import statsmodels.api as sm
    from workbench.agent.context_tools import _bounded_survey_design
    from workbench.artifacts import read_json
    from workbench.postestimation.registry import run_operation
    from workbench.postestimation import PostestimationRefusal

    seen = []
    fit = sm.GLM.fit

    def record_fit(self, *args, **kwargs):
        seen.append(self.nobs)
        return fit(self, *args, **kwargs)

    monkeypatch.setattr(sm.GLM, "fit", record_fit)
    root, result = _packet(tmp_path, model, case="domain")
    assert seen == [result["nobs_subpopulation"]]
    bounded = _bounded_survey_design([result])
    assert bounded["link"] == result["survey_design"]["link"] and bounded["information"] == "observed"
    kernel = read_json(root / f"model_results/inference_kernels/{model}_1.json")
    with pytest.raises(PostestimationRefusal):
        run_operation("lr", [kernel, kernel], {})


@pytest.mark.parametrize("model", MODELS)
def test_source_column_names_are_resolved_before_fitting(tmp_path, model):
    from workbench.artifacts import read_json

    names = {"weight": "Sample Weight", "stratum": "School Stratum", "psu": "Sampling Unit"}
    root, result = _packet(tmp_path, model, data=_data().rename(columns=names),
                           **{key: names[col] for key, col in DESIGN.items()})
    assert result["coefficients"]["x2"]["std_error"] == pytest.approx(_reference("checked-stata", "full", model)[2, 2], rel=1e-10)
    assert read_json(root / "run_inputs.json")["form"]["sampling_weight"] == names["weight"]


@pytest.mark.parametrize("model", MODELS)
def test_survey_fit_names_a_constant_outcome_and_its_remedy(tmp_path, model):
    from workbench.artifacts import read_json

    data = _data()
    data[MODELS[model]] = 0
    status, root = _run(tmp_path, model, data=data)
    assert status in {"failed", "blocked"}
    issues = read_json(root / "errors.json")["issues"]
    assert any(MODELS[model] in issue["message"] for issue in issues)

@pytest.mark.parametrize("case", ["full", "equal", "domain"])
def test_unweighted_sample_tests_do_not_appear_as_design_inference(tmp_path, case):
    from workbench.artifacts import read_json

    root, packet = _packet(tmp_path, "logit", case=case)
    assert not list((root / "statistical_tests").glob("*.json")), "Withhold ordinary tests on survey rows"
    assert "unweighted" in packet["method_notice"].lower() and "tests" in packet["method_notice"].lower()
    assert not read_json(root / "diagnostic_summary.json").get("statistical_evidence")
    html = (root / "reports/report.html").read_text()
    assert "unweighted" in html.lower() and "Design-based" in html
    assert "variable importance is based" not in html


@pytest.mark.parametrize("tests", [{"paired_columns": [["x1", "x2"]]}, {"reference_means": {"x1": 1.0}}])
def test_do_not_silently_drop_a_requested_test_under_a_sampling_design(tmp_path, tests):
    from workbench.artifacts import read_json

    status, root = _run(tmp_path, "logit", statistical_tests=tests)
    assert status in ("failed", "blocked")
    reason = read_json(root / "errors.json")["issues"][-1]["message"]
    assert "statistical_tests" in reason and next(iter(tests)) in reason and "design" in reason
    assert not list((root / "statistical_tests").glob("*.json"))


@pytest.mark.parametrize("case,need", [("lonely", "survey_lonely_psu"), ("missing", "column"), ("negative", "1 row ")])
def test_survey_refusals_give_a_next_step(tmp_path, case, need):
    from workbench.artifacts import read_json

    data = _data()
    options = {}
    if case == "lonely":
        data = data.iloc[:-5]
    if case == "negative":
        data.loc[0, "weight"] = -1
    if case == "missing":
        options["survey_psu_col"] = "missing_unit"
    status, root = _run(tmp_path, "logit", data=data, **options)
    assert status in ("failed", "blocked")
    reason = read_json(root / "errors.json")["issues"][-1]["message"]
    assert need in reason and "Check" in reason


def test_automatic_sample_tests_keep_the_saved_policy_and_plain_analysis(tmp_path, monkeypatch):
    from workbench.contracts.model import result_versions
    from test_v192_engine_versions import _rerun

    for folder in ("before", "plain", "empty"):
        (tmp_path / folder).mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", 1)
        source, old = _packet(tmp_path / "before", "logit")
    repeated = _rerun(source, {})
    plain, ordinary = _packet(tmp_path / "plain", "logit", sampling_weight="", survey_strata_col="", survey_psu_col="")
    first = (source / "statistical_tests/evidence.json").read_bytes()
    assert first == (repeated / "statistical_tests/evidence.json").read_bytes()
    assert "survey_design" not in old and "survey_design" not in ordinary
    assert (plain / "statistical_tests/evidence.json").is_file()
    new, design = _packet(tmp_path / "empty", "logit", statistical_tests={"paired_columns": [], "reference_means": {}})
    assert not (new / "statistical_tests/evidence.json").exists()
    assert design["survey_design"]["inference_degf"] == 8


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("lost_on_complete_cases", [False, True])
def test_survey_cannot_drop_a_one_level_factor(tmp_path, model, lost_on_complete_cases):
    from workbench.artifacts import read_json

    data = _data()
    data["sector"] = "east"
    if lost_on_complete_cases:
        data.loc[0, "sector"] = "west"
        data.loc[0, "x1"] = np.nan
    status, root = _run(tmp_path, model, data=data, x=["sector", "x1"])
    assert status in {"blocked", "failed"}, "Refuse a one-level factor before it vanishes from the design"
    issue = read_json(root / "errors.json")["issues"][-1]
    assert all(part in issue["message"] for part in ("sector", "one level", "Remove"))
    assert not (root / f"model_results/{model}_1.json").exists()


def test_survey_checks_indicator_size_before_expansion(monkeypatch):
    import patsy
    from workbench.econometrics.runner import MAX_OLS_INDICATOR_COLUMNS
    from workbench.survey.adapters import survey_frame

    data = pd.DataFrame({"response": 1, "category": np.arange(MAX_OLS_INDICATOR_COLUMNS + 1)})
    monkeypatch.setattr(patsy, "dmatrix", lambda *a, **kw: pytest.fail("Check the design size before allocating it"))
    with pytest.raises(ValueError, match="category .*group"):
        survey_frame(data, "response", ["category"], ["category"], None, ("binary",))

@pytest.mark.parametrize("bad,position", [(np.inf, 0), (-np.inf, 1), (np.inf, -1)])
def test_numeric_role_inference_surfaces_infinity_as_a_named_fit_error(tmp_path, bad, position):
    from workbench.artifacts import read_json
    from workbench.variable_roles import infer_variable_roles

    frame = _data()
    column = "rate"
    frame[column] = frame.x1
    frame.loc[frame.index[position], column] = bad
    if position == 0:
        with pytest.raises(OverflowError):
            infer_variable_roles(frame, [column])
    status, root = _run(tmp_path, "probit", data=frame, x=["x2", column])
    assert status in {"failed", "blocked"}
    issues = read_json(root / "errors.json")["issues"]
    assert any(column in issue["message"] and "finite" in issue["message"].lower() for issue in issues)
    assert not list((root / "model_results").glob("*.json"))
