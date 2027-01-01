import json

import numpy as np
import pandas as pd
import pytest

from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.econometrics.runner import run_did, run_event_study
from workbench.engine.did_diagnostics import build_did_diagnostics, prepare_did_att
from workbench.engine.did_spec import normalize_did_input
from workbench.engine.goodman_bacon import goodman_bacon_decompose
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


def staggered(case="full"):
    unit = np.repeat(np.arange(30), 9)
    year = np.tile(np.arange(2000, 2009), 30)
    cohort = np.repeat([2003, 2005, 0], 90)
    d = ((cohort > 0) & (year >= cohort)).astype(int)
    y = np.where(unit == 0, 800, unit) + 2 * (year - 2000) + 2 * d
    if case != "exact":
        y = y + np.random.default_rng(16344).normal(0, .15, len(unit))
    df = pd.DataFrame(dict(id=unit, year=year, cohort=cohort, d=d, y=y))
    if case == "empty":
        df.loc[4, "y"] = np.nan
    if case == "absent":
        df = df.drop(4)
    if case in ("adjusted", "raw", "control_gap"):
        df["z"] = d + np.random.default_rng(22048).normal(0, .18, len(unit))
        df["y"] = y - 5*d + 5*df.z
        if case == "control_gap":
            df.loc[4, "z"] = np.nan
    return df


def decompose(df, y="y"):
    return goodman_bacon_decompose(df, y=y, entity="id", time="year", cohort="cohort")


def comparison(frame, x=None, **settings):
    norm = normalize_did_input(frame, mode="cohort", entity="id", time="year", y="y", cohort="cohort")
    _, fitted = run_did(norm.frame, y="y", x=x or [], entity="id", time="year", model_id="did_1", **settings)
    return norm, fitted


def diagnostics(norm, fitted, **settings):
    return build_did_diagnostics(fitted, norm, norm.frame, **settings)


def workflow(base, case):
    frame = staggered(case)
    base.mkdir(exist_ok=True)
    src = base / "sample.csv"
    frame.to_csv(src, index=False)
    root = create_project(base, "comparison").root
    cols = ["z"] if case in ("adjusted", "control_gap") else []
    out = run_workflow(root, [src], mode="explicit", model_type="did", y="y", x=cols,
                       entity_col="id", time_col="year", did_mode="cohort", did_cohort_col="cohort")
    assert out["status"] == "completed"
    return root / "runs" / out["run_id"]


@pytest.mark.parametrize("case,var", [("empty", "y"), ("absent", "year"), ("adjusted", "z"), ("control_gap", "z")])
def test_do_not_publish_a_different_comparison_as_the_did_explanation(tmp_path, case, var):
    run = workflow(tmp_path, case)
    diag = json.loads((run / "did_diagnostics.json").read_bytes())
    primary = json.loads((run / "model_results/did_1.json").read_bytes())
    assert diag["att"]["estimate"] == primary["coefficients"]["_did_D"]["estimate"]
    assert primary["nobs"] == (270 if case == "adjusted" else 269)
    bacon = diag["goodman_bacon"]
    assert not bacon["applicable"] and not bacon["components"]
    assert bacon["weighted_avg"] is None and bacon["forbidden_weight"] is None
    assert var in bacon["message"] and "TWFE" in bacon["message"]
    assert "mixes" not in diag["interpretation_restriction"]
    saved = json.loads((run / "model_results/did_1.completion.json").read_bytes())
    assert saved["diagnostics"]["did"] == diag
    if var == "z":
        norm, _ = comparison(staggered(case), ["z"])
        expected = run_event_study(norm.frame, y="y", x=["z"], entity="id", time="year",
                                   event_time_col="_did_event_time")
        published = diag["event_study"]
        assert published["excluded_controls"] == ["z"] and published["nobs"] == 270
        assert "unadjusted" in diag["parallel_trends"]["message"].lower()
        args = dict(y="y", entity="id", time="year", event_time_col="_did_event_time")
        standalone = run_event_study(norm.frame, x=[], **args)
        for field in ("coef", "se", "ci_lower", "ci_upper"):
            assert published[field] == standalone[field]
        adjusted = run_event_study(norm.frame, x=published["excluded_controls"], **args)
        assert adjusted["coef"] == expected["coef"] and adjusted["nobs"] == primary["nobs"]
        assert adjusted["coef"] != published["coef"]
        assert "unadjusted" in json.loads((run / "figures/plan.json").read_bytes())["options"]["did_event_study"]["message"].lower()


@pytest.mark.parametrize("kind", ["repeat", "shift", "null", "infinite", "invalid", "inconsistent", "empty", "no_support"])
def test_every_period_requires_one_real_outcome_and_a_consistent_timing_group(kind):
    frame = staggered()
    if kind == "repeat":
        frame = pd.concat([frame, frame.iloc[[5]]])
    elif kind == "shift":
        frame.loc[4, "year"] = 2010
    elif kind == "null":
        frame.loc[2, "id"] = np.nan
    elif kind == "infinite":
        frame.loc[1, "y"] = -np.inf
    elif kind == "invalid":
        frame["cohort"] = frame.cohort.astype(object)
        frame.loc[frame.id == 3, "cohort"] = "broken"
    elif kind == "inconsistent":
        frame.loc[2, "cohort"] = 2005
    elif kind == "empty":
        frame = frame.iloc[:0]
    else:
        frame["cohort"] = 0
    with pytest.raises(ValueError, match="DID_"):
        decompose(frame)


def test_a_complete_grid_does_not_establish_the_fitted_sample_or_estimate():
    df = staggered().assign(region=lambda d: d.id % 6)
    df.loc[15, "region"] = np.nan
    norm, fitted = comparison(df, cluster_col="region")
    bad = diagnostics(norm, fitted, cluster_col="region")["goodman_bacon"]
    assert bad["applicable"] is False and "region" in bad["message"]
    norm, fitted = comparison(staggered())
    att = prepare_did_att(fitted)
    changed = {**att, "estimate": att["estimate"] + 0.000001}
    bad = diagnostics(norm, fitted, prepared_att=changed)["goodman_bacon"]
    assert bad["applicable"] is False and "reconstruct" in bad["message"]
    other = norm.frame.assign(id=lambda d: d.id+100)
    assert not build_did_diagnostics(fitted, norm, other)["goodman_bacon"]["applicable"]


def test_invariant_to_order_and_outcome_origin_even_when_names_overlap_internal_labels():
    frame = staggered("exact").sample(frac=1, random_state=30)
    frame.index = np.zeros(len(frame), dtype=int)
    original = frame.copy()
    for offset in [0, 2**55, -2**55]:
        moved = frame.assign(y=frame.y+offset)
        result = decompose(moved.rename(columns={"y": "_grp"}), y="_grp")
        assert result["weighted_avg"] == pytest.approx(2., abs=1e-12)
        assert sum(row["weight"] for row in result["components"]) == pytest.approx(1, abs=1e-14)
    pd.testing.assert_frame_equal(frame, original)


def test_new_and_historical_decomposition_are_versioned():
    norm, fitted = comparison(staggered("empty"))
    with applying_fit_policy({"fit_policy_version": 5}):
        old = diagnostics(norm, fitted)
        assert old["goodman_bacon"]["applicable"] and old["goodman_bacon"]["weighted_avg"] < -12
    assert not diagnostics(norm, fitted)["goodman_bacon"]["applicable"]
    norm, fitted = comparison(staggered())
    diag = diagnostics(norm, fitted)
    assert diag["goodman_bacon"]["applicable"]
    assert diag["goodman_bacon"]["weighted_avg"] == pytest.approx(diag["att"]["estimate"], abs=1e-12)


@pytest.mark.parametrize("model", ["did", "cs_did", "sa_did"])
@pytest.mark.parametrize("error,column", [("typo", "cohort"), ("rounding", "year"), ("status", "d")])
def test_unverified_treatment_timing_never_turns_into_a_new_comparison(tmp_path, model, error, column):
    df = staggered()
    settings = dict(did_mode="cohort", did_cohort_col="cohort")
    if error == "typo":
        df["cohort"] = df.cohort.astype(object)
        df.loc[df.id == 1, "cohort"] = "2O03"
    elif error == "rounding":
        df.year += 2**55
        df.loc[df.cohort > 0, "cohort"] += 2**55
    else:
        settings = dict(did_mode="status", did_status_col="d")
        df.loc[7, "d"] = 2
    file = tmp_path / "panel.csv"
    df.to_csv(file, index=False)
    root = create_project(tmp_path, model).root
    out = run_workflow(root, [file], mode="explicit", model_type=model, y="y", x=[], entity_col="id",
                       time_col="year", **settings)
    folder = root / "runs" / out["run_id"]
    assert out["status"] != "completed"
    err = (folder / "errors.json").read_text()
    assert column in err and "row" in err and "DID_" in err
    assert not (folder / f"model_results/{model}_1.json").exists()


def test_reference_timing_sentinels_and_error_locations():
    from workbench.engine.did_spec import validate_did_spec

    panel = staggered()
    check = dict(mode="cohort", entity="id", time="year", y="y", cohort="cohort")
    panel["cohort"] = panel.cohort.astype(object)
    for marker in (None, "never", -1, "0", np.inf):
        panel.loc[panel.id >= 20, "cohort"] = marker
        assert np.isnan(validate_did_spec(panel, **check)[25])
    panel.loc[panel.id == 1, "cohort"] = "typo"
    with pytest.raises(ValueError, match="cohort.*row 10"):
        validate_did_spec(panel, **check)
    with applying_fit_policy({"fit_policy_version": 5}):
        assert np.isnan(validate_did_spec(panel, **check)[1])


@pytest.mark.parametrize("case", ["empty", "absent"])
def test_missing_cell_location_names_the_unit_and_wave(case):
    with pytest.raises(ValueError, match="id=0.*year=2004"):
        decompose(staggered(case))


@pytest.mark.parametrize("cohorts", [(2003, 2005, 2007), (2001, 2003, 0), (2005, 2005, 0)])
def test_weighted_comparisons_recover_an_unadjusted_fit_with_unequal_groups(cohorts):
    df = staggered()
    df["cohort"] = np.repeat(cohorts, np.array([4, 11, 15])*9)
    norm, fitted = comparison(df)
    bacon = diagnostics(norm, fitted)["goodman_bacon"]
    assert bacon["applicable"]
    assert bacon["weighted_avg"] == pytest.approx(fitted.params["_did_D"], abs=1e-12)


def test_true_zero_adoption_in_status_mode_remains_a_treated_cohort():
    df = staggered()
    df.year -= 2003
    norm = normalize_did_input(df, mode="status", status="d", entity="id", time="year", y="y", for_fit=True)
    _, fit = run_did(norm.frame, y="y", x=[], entity="id", time="year", model_id="did_1")
    bacon = diagnostics(norm, fit)["goodman_bacon"]
    assert bacon["applicable"] and bacon["weighted_avg"] == pytest.approx(fit.params["_did_D"], abs=1e-12)


def test_a_different_weighted_or_relabelled_fit_is_not_accepted():
    from linearmodels.panel import PanelOLS

    norm, fitted = comparison(staggered())
    panel = norm.frame.set_index(["id", "year"])
    weighted = PanelOLS.from_formula("y ~ 1 + _did_D + EntityEffects + TimeEffects", panel,
                                     weights=np.linspace(1, 2, len(panel))).fit()
    result = diagnostics(norm, weighted)["goodman_bacon"]
    assert not result["applicable"] and "weight" in result["message"]
    changed = norm.frame.assign(y=norm.frame.y + 1)
    assert not build_did_diagnostics(fitted, norm, changed)["goodman_bacon"]["applicable"]
    changed = norm.frame.assign(_did_cohort=2005.)
    assert not build_did_diagnostics(fitted, norm, changed)["goodman_bacon"]["applicable"]


def test_cohort_literals_follow_the_script_grammar_without_coalescing_adjacent_periods():
    from workbench.engine.did_spec import verified_periods

    valid = ["\u0085+٢.٠_٠٣e+٠_٣\u3000", "1e308", "1e-300", "2_003", "3.0000000000000004"]
    assert verified_periods(pd.Series(valid), cohort=True).tolist() == list(map(float, valid))
    assert verified_periods(pd.Series([".1","1.2"])).tolist() == [.1,1.2]
    for bad in ("1e309", "1e-400", "2__003", str(2**55+1), "2003.000000000000001", "1.0000000000000001e18"):
        for adoption in (True,False):
            with pytest.raises(ValueError, match="period.*row 2"):
                verified_periods(pd.Series(["1", bad], name="period"), cohort=adoption)


@pytest.mark.parametrize("mode", ["status", "path"])
def test_no_treatment_by_rounding(mode):
    from workbench.engine.dcdh_spec import normalize_treatment_path
    from workbench.engine.did_spec import validate_did_spec

    frame = staggered()
    frame["d"] = frame.d.astype(str)
    for i, value in [(0, "1e-400"), (3, "1.00000000000000001")]:
        frame.loc[i, "d"] = value
        with pytest.raises(ValueError, match=f"d.*row {i+1}"):
            if mode == "status":
                validate_did_spec(frame, mode=mode, entity="id", time="year", y="y", status="d")
            else:
                normalize_treatment_path(frame, entity="id", time="year", y="y", treatment="d", method_version=2)
        frame.loc[i, "d"] = str(int(i > 0))


def test_period_spelling_is_not_a_second_observation():
    from workbench.engine.did_spec import validate_did_spec

    frame = staggered()
    frame["year"] = frame.year.astype(str)
    frame.loc[1, "year"] = frame.year[0] + ".0"
    with pytest.raises(ValueError, match="DID_DUPLICATE_OBS"):
        validate_did_spec(frame, mode="cohort", entity="id", time="year", y="y", cohort="cohort")
