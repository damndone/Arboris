"""An estimate must be unique on the rows the model actually uses."""
import json

import numpy as np
import pytest

from test_v192_fitted_values import FITS
from test_v192_term_names import data
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.econometrics.runner import run_ols, run_poisson
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


def fit(case, source, columns, categories=None):
    function, y, _, options = FITS[case]
    return function(source, y, columns, model_id="estimate", categorical_x=categories, **options)[0]


@pytest.mark.parametrize("case", FITS)
@pytest.mark.parametrize("design", ["proportional", "constant", "joint", "after_drop"])
def test_nonunique_coefficients_are_refused_with_the_affected_terms(data, case, design):
    frame = data.assign(exposure=0.5 + data.x.abs(), first=2 * data.z, second=data.z)
    columns = ["first", "second"]
    if design == "constant":
        frame["first"] = 1
    if design == "joint":
        frame["first"] = frame.x
        frame["sum"] = frame.x + frame.z
        columns.append("sum")
    if design == "after_drop":
        frame.loc[0, "first"] += 1
        frame.loc[0, FITS[case][1]] = np.nan
    with pytest.raises(ValueError, match="(?i)collinear") as failure:
        fit(case, frame, columns)
    message = str(failure.value)
    assert "first" in message and "remove" in message.lower()
    assert ("second" in message) == (design != "constant")
    assert design != "joint" or "sum" in message
    assert design != "after_drop" or "699" in message


@pytest.mark.parametrize("case", [*FITS, "linear"])
@pytest.mark.parametrize("condition", ["vacant", "missing", "disjoint"])
def test_empty_estimation_sample_is_named_before_patsy_or_linear_algebra(data, case, condition):
    source = data.assign(exposure=0.5 + data.x.abs(), first=data.x, second=data.z)
    if condition == "vacant":
        source = source.iloc[:0]
    elif condition == "missing":
        source["first"] = np.nan
    else:
        source.loc[::2, "first"] = np.nan
        source.loc[1::2, "second"] = np.nan
    with pytest.raises(ValueError, match="0 complete rows") as failure:
        if case == "linear":
            run_ols(source, "x", ["first", "second"], False, "reported")
        else:
            fit(case, source, ["first", "second"])
    message = str(failure.value)
    assert "first" in message and "missing" in message.lower()
    assert condition != "disjoint" or "second" in message


@pytest.mark.parametrize("case", FITS)
@pytest.mark.parametrize("categorical", [True, False])
def test_single_remaining_category_is_not_a_zero_effect(data, case, categorical):
    source = data.assign(exposure=0.5 + data.x.abs(), sector=np.where(data.index == 0, "absent", "present"))
    source.loc[0, "x"] = np.nan
    with pytest.raises(ValueError, match="sector.*only one level.*699"):
        fit(case, source, ["sector", "x"], {"sector"} if categorical else set())


@pytest.mark.parametrize("value", [1.0, 0.0, -7.0, 2.0**41])
@pytest.mark.parametrize("covariance", ["hc3", "unadjusted", "clustered"])
def test_redundant_intercept_is_omitted_before_delivering_an_ols_fit(data, value, covariance):
    frame = data.assign(fixed=value, firm=data.index % 25)
    options = {"cluster_col": "firm"} if covariance == "clustered" else {}
    def estimate(source, columns):
        return run_ols(source, "x", columns, False, "estimate", covariance=covariance, **options)[0]
    actual = estimate(frame, ["fixed", "z"])
    expected = estimate(frame, ["z"])
    assert [item["variable"] for item in actual["omitted_terms"]] == ["fixed"]
    assert actual["coefficients"] == expected["coefficients"]
    np.testing.assert_array_equal(actual["fitted_values"], expected["fitted_values"])
    assert actual["coefficients"]["z"]["estimate"] == pytest.approx(-0.0324925990359845, abs=1e-14, rel=0)


def test_after_an_omission_the_original_analysis_rows_stay_fixed(data):
    frame = data.assign(fixed=1.0, copy=2 * data.z, weight=1.0 + data.x.abs())
    frame.loc[4, "fixed"] = np.nan
    frame.loc[6, "copy"] = np.nan
    frame.index = np.arange(len(frame)) // 2
    def run(df, x):
        return run_ols(df, "x", x, False, "weighted", weights={"kind": "analysis", "column": "weight"})[0]
    answer = run(frame, ["fixed", "z", "copy"])
    reference = run(frame.dropna(subset=["fixed", "copy"]), ["z"])
    assert answer["nobs"] == 698 and set(answer["coefficients"]) == {"Intercept", "z"}
    np.testing.assert_array_equal(answer["fitted_values"], reference["fitted_values"])


def test_nonempty_offset_cannot_be_lost_or_change_the_sample_without_notice(data):
    for value in (0.0, -1.0, np.inf, np.nan):
        frame = data.assign(duration=1.0)
        frame.loc[13, "duration"] = value
        with pytest.raises(ValueError, match="duration.*positive"):
            run_poisson(frame, "visits", ["x"], "rate", exposure_col="duration")
    with pytest.raises(ValueError, match="duration"):
        run_poisson(data, "visits", ["x"], "rate", exposure_col="duration")


def test_prior_rate_fit_can_still_be_read_and_recomputed_but_new_runs_must_stop(data):
    source = data.assign(exposure=0.5 + data.x.abs(), x=2 * data.z)
    with applying_fit_policy({"fit_policy_version": 4}):
        legacy = fit("rate", source, ["x", "z"])
    assert set(legacy["coefficients"]) == {"Intercept", "x", "z"}
    assert legacy["coefficients"]["z"]["p_value"] < 0.001
    with pytest.raises(ValueError, match="collinear"):
        fit("rate", source, ["x", "z"])


@pytest.mark.parametrize("case", ["logit", "probit", "poisson", "rate"])
def test_workflow_refuses_before_a_false_coefficient_can_reach_tables(data, tmp_path, case):
    model, outcome = ("poisson" if case == "rate" else case), FITS[case][1]
    source = data.assign(exposure=0.5 + data.x.abs(), first=2 * data.z, second=data.z)
    source["first"] = 2 * (source.z * 10).round() if case == "poisson" else source["first"]
    source["second"] = source["first"] / 2
    fp = tmp_path / "observations.csv"
    source.to_csv(fp, index=False)
    project = create_project(tmp_path, "analysis").root
    columns = ["first", "second"] + (["exposure"] if case == "rate" else [])
    rec = run_workflow(project, [fp], mode="auto", model_type=model, y=outcome, x=columns)
    run = project / "runs" / rec["run_id"]
    errors = json.loads((run / "errors.json").read_text())["issues"]
    assert rec["status"] in {"failed", "blocked"}
    assert any(all(word in item["message"] for word in ("first", "second", "collinear")) for item in errors)
    assert not any(json.loads(p.read_text()).get("coefficients") for p in (run / "model_results").glob("*.json"))


def test_a_partial_dependency_among_category_levels_must_not_publish_pseudoinverse_estimates(data):
    frame = data.assign(coarse=data.index % 3, fine=data.index % 6)
    with pytest.raises(ValueError, match="collinear.*coarse.*fine"):
        run_ols(frame, "x", ["z", "coarse", "fine"], False, "m", categorical_x={"coarse", "fine"})


def test_a_shift_and_change_of_units_do_not_create_a_second_slope(data):
    shifted = (data.z * 4).round() + 2**40
    frame = data.assign(first=shifted, second=(shifted - 2**40) * 2**-20, exposure=1.0)
    with pytest.raises(ValueError, match="collinear.*first.*second"):
        fit("rate", frame, ["first", "second"])
    distinct = data.assign(first=data.z * 2**-18, second=data.x * 2**19, exposure=1.0)
    answer = fit("rate", distinct, ["first", "second"])
    assert set(answer["coefficients"]) == {"Intercept", "first", "second"}


def test_standalone_linear_workflow_cannot_treat_an_alias_as_an_effect(data):
    from workbench.services.workflow_capability_adapters import _execute_auto_model, WorkflowCapabilityAdapterError
    form = {"operation_id": "analysis", "column_bindings": {"outcome": "x", "features": ["z", "copy"]}}
    with pytest.raises(WorkflowCapabilityAdapterError, match="collinear.*z.*copy"):
        _execute_auto_model(data.assign(copy=2 * data.z), form)


@pytest.mark.parametrize("case", [*FITS, "linear"])
def test_repeated_or_empty_predictors_do_not_disappear_in_the_formula(data, case):
    frame = data.assign(exposure=0.5 + data.x.abs())
    for columns, problem in [(["z", "z"], "Repeated.*z"), ([], "Select.*predictor")]:
        with pytest.raises(ValueError, match=problem):
            if case == "linear":
                run_ols(frame, "x", columns, False, "fit")
            else:
                fit(case, frame, columns)


def test_a_numerically_unstable_but_distinct_predictor_is_not_automatically_omitted(data):
    frame = data.assign(copy=data.z + 2.0 ** -44 * data.x)
    with pytest.raises(ValueError, match="(?i)(collinear|rank).*z.*copy"):
        run_ols(frame, "visits", ["z", "copy"], False, "fit")


def test_only_a_new_omission_carries_the_new_fit_marker(data):
    frame = data.assign(fixed=1.0)
    with applying_fit_policy({"fit_policy_version": 4}):
        previous, _ = run_ols(frame, "x", ["fixed", "z"], False, "fit")
    current, _ = run_ols(frame, "x", ["fixed", "z"], False, "fit")
    assert "fit_policy_version" not in previous and "fixed" in previous["coefficients"]
    assert current["fit_policy_version"] >= 5 and "fixed" not in current["coefficients"]
