"""Use full log probabilities, parameter counts and actual response samples."""
import math

import numpy as np
import pytest
import statsmodels.api as sm

from test_v192_fitted_values import FITS
from test_v192_results_interpretation import read_run
from test_v192_results_ratios import estimate, samples
from test_v192_survey_models import _packet
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.econometrics.normalize import normalize_statsmodels_result
from workbench.report_view_model import build_regression_table


def model(samples, case):
    return estimate(case, samples["units_id"], "u" if FITS[case][1] == "yes" else "small")


@pytest.mark.parametrize("case", FITS)
def test_verified_likelihood_counts_free_parameters_only(samples, case):
    answer = model(samples, case)
    with applying_fit_policy({"fit_policy_version": 4}):
        old = model(samples, case)
    n = len(samples["units_id"])
    k = 3 if case in {"nb1", "nb2"} else 2
    assert old["llf"] == answer["llf"]
    assert answer["aic"] == -2 * answer["llf"] + 2 * k
    assert answer["bic"] == -2 * answer["llf"] + math.log(n) * k
    basis = answer["information_criteria"]
    assert basis["basis"] == "full_log_likelihood"
    assert basis["includes_response_constants"] is True
    assert basis["nobs"] == n and basis["parameter_count"] == k
    assert basis["estimated_ancillary"] == k - 2
    assert basis["measure"] == ("binary" if FITS[case][1] == "yes" else "count")
    assert "information_criteria" not in old
    for key in ("fitted_values", "residuals"):
        assert old[key] == answer[key]
    for name, row in old["coefficients"].items():
        assert row["estimate"] == answer["coefficients"][name]["estimate"]
    if case in {"glm-poisson", "rate", "glm-binary", "fixed", "glm-nb"}:
        assert old["bic"] < 0 and old["bic"] != answer["bic"]
    else:
        assert old["bic"] == answer["bic"]


@pytest.mark.parametrize("case, ll, aic, bic", [
    ("poisson", -1944.849307306349, 3893.698614612697, 3903.514125170662),
    ("glm-poisson", -1944.849307306349, 3893.698614612697, 3903.514125170662),
    ("rate", -2136.939931452192, 4277.879862904383, 4287.695373462348),
    ("probit", -454.6869781001427, 913.3739562002854, 923.1894667582496),
    ("fixed", -1831.303325926118, 3666.606651852236, 3676.4221624102),
    ("glm-nb", -1831.303325926118, 3666.606651852236, 3676.4221624102),
    ("nb1", -1834.155880040513, 3674.311760081026, 3689.035025917973),
    ("nb2", -1830.246172392633, 3666.492344785267, 3681.215610622213),
    ("logit", -455.0734786150775, 914.146957230155, 923.9624677881193),
    ("glm-binary", -455.0734786150775, 914.146957230155, 923.9624677881193),
])
def test_r_and_stata_use_the_same_quantity_for_equivalent_models(samples, case, ll, aic, bic):
    packet = model(samples, case)
    np.testing.assert_allclose([packet[key] for key in ("llf", "aic", "bic")], [ll, aic, bic], rtol=0, atol=1e-10)


def test_mixed_criteria_previously_reversed_the_order(samples):
    with applying_fit_policy({"fit_policy_version": 4}):
        assert model(samples, "rate")["bic"] < model(samples, "poisson")["bic"]
    assert model(samples, "rate")["bic"] > model(samples, "poisson")["bic"]


def comparison(left, right):
    table = build_regression_table([("one", left), ("two", right)])
    return table["criteria_comparison"]


def test_compatible_criteria_allow_different_links_but_need_the_same_observed_response(samples):
    cases = [dict(model(samples, case), y_column=FITS[case][1]) for case in ("poisson", "glm-poisson", "rate", "logit", "probit")]
    ordinary, generalized, rate, binary, index = cases
    for pair in [(ordinary, generalized), (ordinary, rate), (binary, index)]:
        assert comparison(*pair)["comparable"] is True
    for altered in (binary, dict(rate, y_column="another"), dict(rate, survey_design={"n_psu": 4}),
                    dict(rate, information_criteria=None), dict(rate, bic=float("nan")), dict(rate, nobs=2),
                    dict(rate, information_criteria={**rate["information_criteria"], "includes_response_constants": False}),
                    dict(rate, bic=rate["bic"] + 1), dict(rate, information_criteria={**rate["information_criteria"], "basis": "deviance"})):
        verdict = comparison(ordinary, altered)
        assert verdict["comparable"] is False and "Do not rank" in verdict["reason"]


def test_equal_numbers_of_rows_cannot_mask_different_observations_or_values(samples):
    df = samples["units_id"].copy()
    df.loc[[0, 1], "visits"] = df.loc[0, "visits"]
    def fit(frame, missing):
        x = frame.copy()
        x.loc[missing, "small"] = np.nan
        return dict(estimate("glm-poisson", x, "small"), y_column="visits")
    first = fit(df, 0)
    second = fit(df, 1)
    changed = fit(df.assign(visits=df.visits + 1), 0)
    assert first["nobs"] == second["nobs"] == changed["nobs"] == len(df) - 1
    assert first["information_criteria"]["nobs"] == first["nobs"]
    assert comparison(first, second)["comparable"] is False
    assert comparison(first, changed)["comparable"] is False


@pytest.mark.parametrize("setting", ["weighted", "fractional", "rank", "trials"])
def test_unsupported_log_probabilities_do_not_inherit_ordinary_criteria(samples, setting):
    df = samples["units_id"]
    y = df["yes"].astype(float)
    x = sm.add_constant(df[["u"]])
    if setting == "fractional":
        y = y * .9 + .05
    if setting == "rank":
        x["copy"] = x.u
    if setting == "trials":
        y = np.column_stack((2 * y, 2 - 2 * y))
    options = {"freq_weights": 1 + df["yes"]} if setting == "weighted" else {}
    fit = sm.GLM(y, x, family=sm.families.Binomial(), **options).fit()
    result = normalize_statsmodels_result(fit, "fit")
    assert all(result.get(key) is None for key in ("aic", "bic", "llf", "information_criteria"))
    assert "AIC" in result["criteria_unavailable"] and "BIC" in result["criteria_unavailable"]


@pytest.mark.parametrize("case", ["poisson", "rate", "generalized", "negative"])
def test_saved_and_summary_criteria_have_the_same_basis(tmp_path, samples, case):
    packet, summary, _ = read_run(tmp_path, samples, case)
    recorded = packet["information_criteria"]
    quality = summary["model_quality"]
    assert quality["metrics"]["bic"] == packet["bic"]
    assert quality["information_criteria"] == {name: recorded[name] for name in
        ("basis", "parameter_count", "nobs", "measure", "estimated_ancillary")}


@pytest.mark.parametrize("family", ["poisson", "logit", "probit"])
def test_design_weighted_pseudo_likelihood_is_outside_the_comparison(tmp_path, family):
    _, packet = _packet(tmp_path, family)
    for key in ("llf", "aic", "bic", "information_criteria"):
        assert packet.get(key) is None

def test_likelihood_ratio_needs_matching_fixed_offsets(tmp_path, samples):
    import json
    from workbench.orchestrator import run_workflow
    from workbench.postestimation.comparison_data import assert_lr_comparable
    from workbench.postestimation.core import PostestimationRefusal, lr_test
    from workbench.projects import create_project

    project = create_project(tmp_path, "Nested").root
    frame = samples["units_id"]
    source = tmp_path / "counts.csv"
    frame.assign(risk_time=1 + frame.u.abs()).to_csv(source, index=False)

    def fit(terms):
        result = run_workflow(project, [source], mode="auto", model_type="poisson", y="visits",
                              x=terms, covariance="unadjusted")
        root = project / "runs" / result["run_id"]
        assert result["status"] == "completed"
        kernel = json.loads(next((root / "model_results/inference_kernels").glob("*.json")).read_bytes())
        assert kernel["model_type"] == "poisson_rate"
        return root, kernel

    full = fit(["small", "yes", "exposure"])
    restricted = fit(["small", "exposure"])
    different = fit(["small", "risk_time"])
    assert_lr_comparable(*full, *restricted)
    assert abs(lr_test(full[1], restricted[1])["statistic"] - 5.279287485551322) < 1e-10
    with pytest.raises(PostestimationRefusal, match="DIFFERENT_LIKELIHOODS"):
        lr_test(full[1], different[1])
    with pytest.raises(PostestimationRefusal, match="exposure.*risk_time"):
        assert_lr_comparable(*full, *different)

def test_agent_reads_verified_basis_and_withholding_reasons_only(tmp_path, samples):
    from workbench.agent.context_tools_support.summaries_results import _bounded_result_summary

    packet, summary, _ = read_run(tmp_path, samples, "negative")
    root = next((tmp_path / "negative/runs").iterdir())
    def context():
        return _bounded_result_summary(summary, summary_status="complete", preview={"available": True},
                                       model_results=[packet], run_root=root)
    proof = context()["information_criteria"]
    assert proof == summary["model_quality"]["information_criteria"]
    assert proof["parameter_count"] == 3
    assert not any("fingerprint" in key for key in proof)
    summary["model_quality"].pop("information_criteria")
    summary["model_quality"]["criteria_unavailable"] = "AIC withheld. Check units."
    assert context()["criteria_unavailable"] == "AIC withheld. Check units."


def test_one_imputation_is_not_the_pooled_likelihood(tmp_path):
    import json
    from test_multiple_imputation_run import _run

    result, root = _run(tmp_path, "logit", model_type="logit", y="yb")
    assert result["status"] == "completed"
    packet = json.loads((root / "model_results/logit_1.json").read_bytes())
    for key in ("aic", "bic", "llf", "information_criteria"):
        assert key not in packet
        assert key in packet["multiple_imputation"]["omitted_single_dataset_fields"]

def test_an_incompatible_comparison_is_visible_in_generated_html(tmp_path, samples):
    from workbench.projects import create_project, create_run
    from workbench.reporting import render_html_report

    root = create_run(create_project(tmp_path, "Comparison").root, mode="auto").root
    left = dict(model(samples, "logit"), y_column="yes")
    right = dict(model(samples, "poisson"), y_column="visits")
    table = build_regression_table([("one", left), ("two", right)])
    path = render_html_report({"title": "Comparison", "regression_table": table}, root)
    assert "Do not rank" in path.read_text()


@pytest.mark.parametrize("missing", [False, True])
def test_native_and_formula_criteria_refer_to_the_same_rows(tmp_path, samples, missing):
    import json
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    frame = samples["units_id"].copy()
    if missing:
        frame.loc[[0, 6, 12], "small"] = np.nan
    source = tmp_path / "response.csv"
    frame.to_csv(source, index=False)
    project = create_project(tmp_path, "Matched").root
    def fit(name):
        options = dict(covariance="unadjusted", estimation_engine="v2") if name == "poisson" else dict(estimation_engine="v1")
        record = run_workflow(project, [source], mode="auto", model_type=name, y="visits", x=["small"], **options)
        folder = project / "runs" / record["run_id"] / "model_results"
        assert record["status"] == "completed", (folder.parent / "errors.json").read_text()
        return json.loads((folder / (name.split(":")[0] + "_1.json")).read_bytes())
    native, formula = fit("poisson"), fit("glm:poisson")
    assert native["estimation_engine_versions"]["numerical_engine_version"] == "v2"
    assert comparison(native, formula)["comparable"] is True
    assert native["information_criteria"] == formula["information_criteria"]
    assert abs(native["bic"] - formula["bic"]) < 1e-10

@pytest.mark.parametrize("case", ["glm-binary", "glm-poisson", "fixed"])
def test_fractional_quasi_fits_cannot_trigger_an_ordinary_lr_test(samples, case):
    from workbench.contracts.model.inference_kernel import resolve_inference_kernel

    fit, y, _, options = FITS[case]
    frame = samples["units_id"].copy()
    frame[y] = frame[y] * .8 + .1
    current, fitted = fit(frame, y, ["u"], "quasi", **options)
    assert current["convergence"]["converged"] and "criteria_unavailable" in current
    kernel = resolve_inference_kernel(model_id="quasi", model_type=current["model_type"],
                                      primary=current, fitted=fitted, recorded=None)
    assert "coef_vcov" in kernel["interfaces"]
    assert "loglik" not in kernel["interfaces"] and kernel["loglik"] is None
    assert kernel["unavailable"]["loglik"] == current["criteria_unavailable"]
    with applying_fit_policy({"fit_policy_version": 4}):
        old, _ = fit(frame, y, ["u"], "quasi", **options)
    assert old["llf"] == fitted.llf
    assert old["coefficients"]["u"]["estimate"] == current["coefficients"]["u"]["estimate"]

@pytest.mark.parametrize("model,y", [("glm:binomial", "yes"), ("glm:poisson", "visits")])
def test_a_fractional_fit_remains_readable_without_an_unjustified_lr_p_value(tmp_path, samples, model, y):
    import json
    from types import SimpleNamespace
    from workbench.agent.postestimation_steps import execute_postestimation_step
    from workbench.agent.workflow import WorkflowExecutionError
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    project = create_project(tmp_path, "Fractional").root
    source = tmp_path / "proportions.csv"
    frame = samples["units_id"].copy()
    frame[y] = .1 + .8 * frame[y]
    frame.to_csv(source, index=False)
    runs = []
    for terms in (["small", "exposure"], ["exposure"]):
        record = run_workflow(project, [source], mode="auto", model_type=model, y=y, x=terms)
        assert record["status"] == "completed"
        runs.append(record["run_id"])
        root = project / "runs" / runs[-1]
        packet = json.loads((root / "model_results/glm_1.json").read_bytes())
        assert packet["coefficients"]["exposure"]["estimate"] is not None
        if "small" in terms:
            expected = .00867946273671562 if y == "yes" else .002385887491896987
            assert abs(packet["coefficients"]["small"]["estimate"] - expected) < 1e-10
        assert packet["llf"] is None and packet["bic"] is None
    spec = dict(model_ref="model:glm_1", restricted_model_ref="model:glm_1", restricted_model_run_id=runs[1])
    step = SimpleNamespace(operation_id="postestimation.lr", depends_on=(), spec=spec)
    with pytest.raises(WorkflowExecutionError, match="AIC.*BIC.*" + y):
        execute_postestimation_step(project, runs[0], step)
