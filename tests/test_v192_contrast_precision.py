import json
from fractions import Fraction

import numpy as np
import pandas as pd
import pytest

from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.econometrics.runner import run_cs_did, run_dcdh, run_ols, run_sa_did
from workbench.engine.dcdh_spec import normalize_treatment_path
from workbench.engine.did_spec import normalize_did_input
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


def sample(x0=0, y0=0):
    x = list(range(-10, 11)) * 4
    return pd.DataFrame({"x": [x0 + v for v in x],
                         "y": [y0 + 3 + 2*v + e for e in (-2, -1, 1, 2) for v in range(-10, 11)]})


def regression(data, covariance="hc3", **kwargs):
    return run_ols(data, "y", ["x"], False, "ols_1", covariance=covariance, **kwargs)


@pytest.mark.parametrize("offset", [10**8, 10**12, 10**15, 2**55, -(2**55), 2**63 + 64])
@pytest.mark.parametrize("column", ["x", "y"])
@pytest.mark.parametrize("policy", [6, 7])
def test_recover_the_intercept_kernel_and_residuals_after_translation(offset, column, policy, monkeypatch):
    monkeypatch.setattr("workbench.contracts.model.result_versions.CURRENT_FIT_POLICY", policy)
    x0, y0 = (offset, 0) if column == "x" else (0, offset)
    df = sample(x0, y0)
    kernel = []
    result, fitted = regression(df, fitted_sink=kernel.append)
    expected, plain = regression(sample())
    assert result["fit_policy_version"] == policy
    assert result["coefficients"]["x"]["estimate"] == pytest.approx(2, abs=1e-14)
    assert result["coefficients"]["x"]["std_error"] == pytest.approx(
        expected["coefficients"]["x"]["std_error"], abs=1e-14)
    assert result["r_squared"] == pytest.approx(float(Fraction(6160, 6265)), abs=1e-14)
    assert result["coefficients"]["Intercept"]["estimate"] == pytest.approx(float(3+y0-2*x0), rel=1e-15)
    np.testing.assert_allclose(fitted.resid, np.repeat([-2., -1., 1., 2.], 21), rtol=0, atol=2e-14)
    expected_values = np.array([float(y0 + 3 + 2*i) for i in range(-10, 11)] * 4)
    for got in [result["fitted_values"], fitted.fittedvalues, fitted.predict(), fitted.predict(df)]:
        np.testing.assert_allclose(got, expected_values, rtol=2e-16, atol=2e-14)
    assert abs(np.dot(fitted.resid, sample().x)) < 1e-11
    assert fitted.ssr == pytest.approx(210, abs=1e-12)
    assert fitted.llf == pytest.approx(plain.llf, abs=1e-12)
    ref = []
    regression(sample(), fitted_sink=ref.append)
    transform = np.array([[1., -float(x0)], [0., 1.]])
    for actual, original in [(fitted, plain), (kernel[0], ref[0])]:
        cov = transform @ np.asarray(original.cov_params()) @ transform.T
        np.testing.assert_allclose(actual.cov_params(), cov, rtol=2e-14, atol=1e-15)
        np.testing.assert_allclose(actual.params, [float(y0+3-2*x0), 2.], rtol=1e-15, atol=1e-14)


@pytest.mark.parametrize("covariance", ["unadjusted", "robust", "clustered", "hac"])
def test_covariance_and_missing_rows_share_one_stable_sample(covariance):
    def execute(data):
        data["cluster"] = data.index % 11
        data["period"] = data.index
        options = {"clustered": {"cluster_col": "cluster"}, "hac": {"hac_time_order": "period", "hac_lags": 2}}
        return regression(data, covariance, **options.get(covariance, {}))
    base, _ = execute(sample())
    moved, _ = execute(sample(y0=-2**56))
    for key in ("estimate", "std_error"):
        assert moved["coefficients"]["x"][key] == pytest.approx(base["coefficients"]["x"][key], abs=1e-14)
    assert moved["analysis_sample"] == base["analysis_sample"]


@pytest.mark.parametrize("policy", [6, 7])
def test_translation_preserves_original_data_and_versions_from_csv_to_model_and_kernel(tmp_path, policy, monkeypatch):
    monkeypatch.setattr("workbench.contracts.model.result_versions.CURRENT_FIT_POLICY", policy)
    frame = sample(y0=2**55)
    csv = tmp_path / "translated.csv"
    frame.to_csv(csv, index=False)
    root = create_project(tmp_path, "translation").root
    rec = run_workflow(root, [csv], mode="explicit", model_type="ols", x=["x"], y="y")
    folder = root / "runs" / rec["run_id"]
    assert rec["status"] == "completed", (folder / "errors.json").read_text()[:350]
    saved = json.loads((folder / "model_results/ols_1.json").read_bytes())
    assert saved["coefficients"]["x"]["estimate"] == pytest.approx(2., abs=1e-14)
    assert saved["fit_policy_version"] == policy
    assert saved["estimation_engine_versions"]["numerical_engine_version"] == "v1"
    assert saved["covariance"] == "hc3" and saved["nobs"] == len(frame)
    assert saved["linear_origins"]["y"] == str(2**55 + 3)
    np.testing.assert_array_equal(pd.read_parquet(folder / "processed/cleaned_dataset.parquet").y, frame.y)
    np.testing.assert_allclose(saved["residuals"], np.repeat([-2., -1., 1., 2.], 21), rtol=0, atol=2e-14)


def staggered(shift=0):
    i, t = np.indices((30, 9)).reshape(2, -1)
    cohort = np.where(i < 15, 2004, 0)
    d = (i < 15) & (t >= 4)
    y = (i % 15)*8 + 2*(i % 3 - 1)*t + d
    return pd.DataFrame(dict(id=i, year=t + 2000, cohort=cohort, d=d.astype(int),
                             y=[int(value) + shift for value in y]))


def event_study(frame, method):
    if method == "switch":
        norm = normalize_treatment_path(frame, entity="id", time="year", y="y", treatment="d")
        return run_dcdh(norm, cluster_var=None, B=20)["overall_att"]["estimate"]
    norm = normalize_did_input(frame, mode="cohort", entity="id", time="year", y="y", cohort="cohort")
    args = dict(cluster_var=None, method_version=2, B=20)
    result = (run_sa_did(norm, **args) if method == "interactions" else
              run_cs_did(norm, control_group="never", est_method="dr", covariates=[], anticipation=0,
                         base_period="universal", **args))
    return result["aggregations"]["simple"]["overall"]


@pytest.mark.parametrize("method", ["group", "interactions", "switch"])
@pytest.mark.parametrize("origin", [0, 2**55, -(2**55), 2**63 + 20])
def test_incidental_unit_effects_do_not_swallow_small_identified_effects(method, origin):
    assert event_study(staggered(origin), method) == pytest.approx(1, abs=1e-13)


def crossing():
    i, t = np.indices((30, 9)).reshape(2, -1)
    d = (t >= np.choose(i // 10, [3, 5, 100])).astype(int)
    y = (i + t * (3 + 2*(i % 2)) + d*np.choose(i // 10, [4, -2, 0])) * 10000
    y += np.where(i < 10, np.where(t < 3, -5, 5), 0) * 10**18
    return pd.DataFrame(dict(id=i, year=2000+t, d=d, y=y))


def test_subtraction_is_widened_before_subtracting_and_preserves_within_cell_variance():
    origin = 5 * 10**18
    frame = crossing()
    def estimate(f):
        norm = normalize_treatment_path(f, entity="id", time="year", y="y", treatment="d")
        return run_dcdh(norm, cluster_var=None, B=20)["event_study"]
    actual = estimate(frame)
    frame.loc[frame.id < 10, "y"] -= np.where(frame.year[frame.id < 10] < 2003, -origin, origin)
    expected = estimate(frame)
    assert actual["estimate"][-3:] == [float(origin + 10000)] * 3
    np.testing.assert_allclose(actual["se"], expected["se"], rtol=1e-14, atol=1e-11)


@pytest.mark.parametrize("dtype,first,second", [("int8", -120, 110), ("uint8", 200, 20), ("uint64", 2**63+1000, 0)])
def test_integer_differences_do_not_wrap(dtype, first, second):
    data = staggered()
    values = np.full(len(data), first, dtype=dtype)
    values[data.d == 1] = second
    data.y = values
    assert event_study(data, "switch") == float(second - first)


def test_unrepresentable_contrasts_and_unsupported_intercept_are_refused():
    data = sample()
    data.loc[0, "y"] = -(2**63)
    data.loc[1, "y"] = 2**63 - 1
    with pytest.raises(ValueError, match="y.*(origin|unit|precision)"):
        regression(data)
    with pytest.raises(ValueError, match="intercept"):
        regression(sample(y0=2**55), intercept=False)


def test_v5_keeps_its_historical_fit():
    with applying_fit_policy({"fit_policy_version": 5}):
        old = regression(sample(y0=2**55))[0]
        assert old["coefficients"]["x"]["estimate"] == 1.8125
        assert old["r_squared"] == -1.8421672555948176
        assert event_study(crossing(), "switch") == float(5*10**18 + 10000 - 2**63)


@pytest.mark.parametrize("column", ["x", "y"])
def test_discarded_rows_do_not_control_the_origin(column):
    frame = sample(**{column + "0": 10**15})
    other = "y" if column == "x" else "x"
    frame.loc[len(frame)] = {column: -10**16, other: np.nan}
    result, _ = regression(frame)
    assert result["nobs"] == 84
    assert result["coefficients"]["x"]["estimate"] == pytest.approx(2, abs=1e-14)
    assert result["r_squared"] == pytest.approx(float(Fraction(6160, 6265)), abs=1e-14)


@pytest.mark.parametrize("model", ["dummy", "panel", "did", "event"])
@pytest.mark.parametrize("cov", ["clustered", "robust", "unadjusted"])
def test_equivalent_fixed_effects_preserve_the_same_comparison(model, cov):
    from workbench.econometrics.runner import run_fixed_effects, run_panel_ols, run_did, run_event_study

    def fit(offset):
        data = staggered(offset)
        data["_did_D"] = data.d
        data["event"] = (data.year - data.cohort).where(data.cohort > 0)
        if model == "event":
            return run_event_study(data, "y", [], "id", "year", "event", covariance=cov)
        if model == "dummy":
            return run_fixed_effects(data, "y", ["d"], "id", "year", "fe")
        if model == "did":
            return run_did(data, "y", [], "id", "year", "did", covariance=cov)
        return run_panel_ols(data, "y", ["d"], "id", "year", "panel", covariance=cov)
    base, shifted = fit(0), fit(2**55)
    if model == "event":
        for key in ("coef", "se"):
            np.testing.assert_allclose(shifted[key], base[key], rtol=0, atol=1e-12)
        return
    key = "_did_D" if model == "did" else "d"
    for item in ("estimate", "std_error"):
        assert shifted[0]["coefficients"][key][item] == pytest.approx(base[0]["coefficients"][key][item], abs=1e-12)
    assert shifted[0]["coefficients"]["Intercept"]["estimate"] == pytest.approx(
        base[0]["coefficients"]["Intercept"]["estimate"] + 2**55, rel=3e-16)
    if model != "dummy":
        np.testing.assert_allclose(shifted[1].resids, base[1].resids, rtol=0, atol=1e-12)
        np.testing.assert_allclose(shifted[1].fitted_values, base[1].fitted_values + 2**55, rtol=3e-16, atol=0)


@pytest.mark.parametrize("column", ["x", "y"])
def test_survey_scores_are_in_the_reported_coordinates(column):
    from workbench.survey.adapters import glm_estimator_spec

    spec = glm_estimator_spec(family="ols", glm_family="gaussian", glm_link="identity", y="y", x=["x"])
    weights = np.arange(84) % 4 + 1
    offset = 2**55
    data = sample(**{column + "0": offset})
    ref = spec.refit(sample(), weights)
    fit = spec.refit(data, weights)
    assert fit["x"] == pytest.approx(ref["x"], abs=1e-14)
    expected = ref["(Intercept)"] + (offset if column == "y" else -offset * ref["x"])
    assert fit["(Intercept)"] == pytest.approx(expected, rel=5e-16)
    plain = spec.influence(sample(), weights)
    scores = spec.influence(data, weights)
    np.testing.assert_allclose(scores["x"], plain["x"], atol=1e-14, rtol=1e-14)
    intercept = plain["(Intercept)"] - (offset if column == "x" else 0) * plain["x"]
    np.testing.assert_allclose(scores["(Intercept)"], intercept, atol=1e-14, rtol=1e-14)


@pytest.mark.parametrize("method", ["correlation", "two", "many"])
def test_sample_associations_use_differences_before_conversion(method):
    from workbench.statistical_test_pairs import _pearson, _welch_t_test, _anova

    def run(offset):
        frame = sample(y0=offset)
        frame["group"] = frame.index // (42 if method == "two" else 21)
        if method == "correlation":
            return _pearson(frame, "x", "y")
        return (_welch_t_test if method == "two" else _anova)(frame, "y", "group")
    ref, actual = run(0), run(2**55)
    for key in ("statistic", "p_value"):
        assert actual[key] == pytest.approx(ref[key], abs=1e-14)
    if method == "two":
        assert actual["effect"]["difference"] == 3


def test_instrumental_estimation_cannot_accept_a_different_structural_slope():
    from workbench.econometrics.runner import run_iv_2sls

    def run(offset):
        frame = sample(y0=offset)
        frame["z"] = frame.x + frame.index % 5
        return run_iv_2sls(frame, "y", [], ["x"], ["z"], "iv")[0]
    ref, actual = run(0), run(2**55)
    for key in ("estimate", "std_error"):
        assert actual["coefficients"]["x"][key] == pytest.approx(ref["coefficients"]["x"][key], abs=1e-13)


@pytest.mark.parametrize("method", ["replicate", "linearization"])
def test_survey_variance_uses_one_origin_before_comparing_refits(method):
    from workbench.survey.adapters import glm_estimator_spec
    from workbench.survey.design import SurveyDesign
    from workbench.survey.engine import estimate_with_design

    def execute(shift):
        data = sample(y0=shift)
        design = SurveyDesign(data.assign(w=data.index % 4 + 1, unit=data.index % 12), weight="w", psu="unit")
        spec = glm_estimator_spec(family="ols", glm_family="gaussian", glm_link="identity", y="y", x=["x"])
        return estimate_with_design(design, spec, method=method,
                                    replicate_type="jackknife" if method == "replicate" else None)
    ref, actual = execute(0), execute(2**55)
    np.testing.assert_allclose(actual.covariance, ref.covariance, atol=1e-14, rtol=1e-14)
    assert actual.estimates["x"] == pytest.approx(ref.estimates["x"], abs=1e-14)


@pytest.mark.parametrize("key", ["one_sample_t_test", "paired_t_test", "wilcoxon_signed_rank"])
def test_hypotheses_use_the_same_origin_on_both_sides(key):
    from workbench.statistical_test_evidence import _build_advanced_evidence_results
    from workbench.engine.stages.statistical_tests import _declared_test_targets

    def run(offset):
        frame = sample(y0=offset, x0=offset)
        request = {"paired_columns": [["y", "x"]], "reference_means": {"y": str(offset + 1)}}
        pairs, means = _declared_test_targets(request, frame)
        items = _build_advanced_evidence_results(frame, numeric=list(frame), categorical=[],
                                                 reference_means=means, paired_columns=pairs)
        return next(item for item in items if item["test_type"] == key)
    base, shifted = run(0), run(2**55)
    for name in ("statistic", "p_value", "effect_size"):
        assert shifted[name] == base[name]
    if key == "one_sample_t_test":
        assert shifted["effect_size"]["value"] == 2
        assert shifted["confidence_interval"]["estimate"] == float(2**55 + 3)


def test_accuracy_relative_to_variation_also_handles_intermediate_origins():
    from workbench.econometrics.runner import run_fixed_effects

    model, _ = run_fixed_effects(staggered(10**8), "y", ["d"], "id", "year", "fe")
    assert model["coefficients"]["d"]["estimate"] == pytest.approx(1., abs=1e-12)


@pytest.mark.parametrize("origin", [0, 2**55])
def test_panel_observation_evidence_matches_the_internal_fit_and_not_rounded_levels(origin):
    from workbench.engine.panel_diagnostics import panel_evidence
    from workbench.econometrics.runner import run_panel_ols

    frame = staggered(origin)
    result, fit = run_panel_ols(frame, "y", ["d"], "id", "year", "panel", time_effects=True)
    def status(data):
        return panel_evidence(fit, result, data, y="y", x=["d"], entity="id", time="year")[0]["status"]
    assert status(frame) == "computed"
    frame.loc[0, "y"] += 1
    assert status(frame) == "unavailable"


@pytest.mark.parametrize("column", ["x", "y"])
def test_native_robust_fit_returns_the_same_kernel_after_restoring_the_intercept(column):
    from workbench.estimation_v2.linear import fit_robust_ols

    data = sample(**{column+"0": 2**55})
    kernel = []
    result, _ = regression(data, "robust", native_fit=fit_robust_ols, fitted_sink=kernel.append)
    plain, _ = regression(sample(), "robust")
    assert result["engine"] == "arboris-estimation"
    for key in ["estimate", "std_error"]:
        assert result["coefficients"]["x"][key] == pytest.approx(plain["coefficients"]["x"][key], abs=1e-14)
    assert list(kernel[0].params) == [row["estimate"] for row in result["coefficients"].values()]


def test_outcome_label_cannot_move_an_intercept_twice():
    from workbench.econometrics.runner import run_panel_ols

    frame = staggered(2**55).rename(columns={"y": "Intercept"})
    result, _ = run_panel_ols(frame, "Intercept", ["d"], "id", "year", "panel")
    assert result["coefficients"]["Intercept"]["estimate"] == pytest.approx(2**55+56, rel=1e-15)


def test_mixed_signed_and_floating_pairs_share_the_same_mathematical_zero():
    from workbench.statistical_test_evidence import _build_advanced_evidence_results

    y = np.repeat([0, 8, 16, 24], 4)
    x = y + np.tile([-1, 0, 1, 2], 4)
    for offset in (0, 2**55):
        data = pd.DataFrame(dict(y=(y+offset).astype(float), x=x+offset))
        result = _build_advanced_evidence_results(data, numeric=list(data), categorical=[],
                                                  reference_means=None, paired_columns=[["y", "x"]])
        assert result[0]["effect_size"]["value"] == -.5
        reverse = _build_advanced_evidence_results(data, numeric=list(data), categorical=[],
                                                   reference_means=None, paired_columns=[["x", "y"]])
        assert reverse[0]["effect_size"]["value"] == .5
        assert reverse[0]["statistic"] == -result[0]["statistic"]


@pytest.mark.parametrize("x", [[2**53+i for i in range(4)], [0,2**60,2**60+1,2**60+2],
                                [-(2**63),-2,-1,2**63-1], [0,2**64-3,2**64-2,2**64-1]])
@pytest.mark.parametrize("dtype",[float,int])
def test_ranks_never_create_ties_by_combining_storage_types(x,dtype):
    from workbench.statistical_test_pairs import _rank_correlations

    y = np.array([1,3,2,4],dtype=dtype)
    frame = pd.DataFrame(dict(x=x,y=y))
    ref = _rank_correlations(frame.assign(x=range(len(x))),"x","y")
    assert _rank_correlations(frame,"x","y") == ref
    assert [v for r in ref for v in (r["statistic"],r["p_value"])] == pytest.approx(
        [.8,.2,2/3,1/3],rel=0,abs=5e-16)


@pytest.mark.parametrize("engine", ["v1", "v2"])
def test_the_public_rank_artifact_preserves_sign_and_ties(tmp_path, engine):
    import json
    from workbench.artifacts import initialize_artifact_index
    from workbench.statistical_tests import run_statistical_tests, write_statistical_test_artifacts

    frame = pd.DataFrame(dict(x=[0,2**60,2**60+1,2**60+2],y=[1.,3.,2.,4.]))
    result = run_statistical_tests(frame, analysis_columns=["x","y"], rank_correlation_engine_version=engine)
    initialize_artifact_index(tmp_path)
    write_statistical_test_artifacts(tmp_path, result)
    rows = json.loads((tmp_path/"statistical_tests/rank_correlations.json").read_bytes())["results"]
    assert all(r["nobs"]==4 and not r["warnings"] for r in rows)
    assert [v for r in rows for v in (r["statistic"],r["p_value"])] == pytest.approx(
        [.8,.2,2/3,1/3],rel=0,abs=5e-16)
