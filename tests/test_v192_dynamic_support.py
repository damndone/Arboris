import json

import numpy as np
import pandas as pd
import pytest

from workbench.econometrics.runner import run_dcdh
from workbench.engine.dcdh_spec import normalize_treatment_path
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


def panel(case):
    i, t = np.indices((30, 9)).reshape(2, -1)
    early, late = (1, -6) if case == "late" else (4, -2)
    when = np.choose(i // 10, [3, 8 if case == "late" else 5, 40])
    treated = t >= when
    if case == "reversal":
        treated &= (i >= 10) | (t != 5)
    effect = np.choose(i // 10, [early, late, 0])
    y = i % 10 * 2 + (i % 2) * t + effect * treated
    df = pd.DataFrame(dict(id=i, year=t + 2000, d=treated.astype(int), y=y))
    if case in ("missing", "future", "partial"):
        return df.loc[~((t == (2 if case == "missing" else 5)) & (i < (4 if case == "partial" else 10)))]
    if case == "controls":
        df.loc[(i >= 20) & (t == 7), "y"] = np.nan
    if case == "singleton":
        return df.loc[i >= 9]
    return df


def calculate(df):
    path = normalize_treatment_path(df, entity="id", time="year", y="y", treatment="d")
    return run_dcdh(path, cluster_var=None, B=40)


def workflow(folder, data):
    src = folder / "dynamic.csv"
    data.to_csv(src, index=False)
    root = create_project(folder, "effects").root
    res = run_workflow(root, [src], mode="explicit", model_type="dcdh", y="y", x=[],
                       entity_col="id", time_col="year", did_treatment_path="d")
    return root / "runs" / res["run_id"], res["status"]


def test_late_switchers_cannot_reverse_the_aggregate_in_a_saved_analysis(tmp_path):
    root, status = workflow(tmp_path, panel("late"))
    assert status == "completed"
    d = json.loads((root / "dcdh.json").read_bytes())
    primary = json.loads((root / "model_results/dcdh_1.json").read_bytes())
    assert d["event_study"]["n_switchers"] == [10] * 5
    assert primary["coefficients"]["ATT"]["estimate"] == 1
    assert primary["estimation_engine_versions"]["method_version"] == primary["method_version"] == 2
    assert d["metadata"]["method_version"] == 2 and d["metadata"]["same_switchers"]
    assert "2008" in primary["method_notice"] and "10" in primary["method_notice"]


@pytest.mark.parametrize("case,count,effects,controls", [
    ("late", 10, [1] * 3, [20, 20, 20]),
    ("ordinary", 20, [1] * 3, [20, 20, 10]),
    ("missing", 10, [-2] * 3, [10] * 3),
    ("future", 10, [-2] * 3, [10] * 3),
    ("partial", 16, [.25] * 3, [20, 20, 10]),
    ("controls", 10, [4] * 3, [20, 20, 10]),
    ("reversal", 20, [1, 1, -1], [20, 20, 10]),
])
def test_full_window_precedes_aggregation_and_reports_actual_support(case, count, effects, controls):
    result = calculate(panel(case).sample(frac=1, random_state=14))
    rows = result["event_study"]
    assert rows["n_switchers"][-3:] == [count] * 3
    np.testing.assert_allclose(rows["estimate"][-3:], effects, rtol=0, atol=1e-14)
    assert result["overall_att"]["estimate"] == pytest.approx(np.mean(effects), abs=1e-14)
    diagnostics = result["diagnostics"]
    assert [r["n_controls"] for r in diagnostics["risk_set_by_ell"][-3:]] == controls
    assert diagnostics["sample"]["n_common_switchers"] == count
    for row in diagnostics["risk_set_by_ell"]:
        assert sum(cell["weight"] for cell in row["cohorts"]) == pytest.approx(1)
        assert sum(cell["n_switchers"] for cell in row["cohorts"]) == row["n_switchers"]
        assert all(cell["n_controls"] > 0 for cell in row["cohorts"])
    if count < 20:
        assert result["warnings"] and any("200" in text for text in result["warnings"])
    if case == "late":
        np.testing.assert_allclose(rows["se"][-3:], [.202325659555628, .404651319111256, .6069769786668839],
                                   rtol=0, atol=1e-13)


@pytest.mark.parametrize("step", [2, .5, .1])
def test_uniform_waves_do_not_require_unit_spaced_labels(step):
    df = panel("ordinary")
    df.year = 2000 + (df.year - 2000) * step
    out = calculate(df)
    assert out["event_study"]["estimate"] == [0, 0, 1, 1, 1]
    assert out["metadata"]["period_step"] == pytest.approx(step)


@pytest.mark.parametrize("year", [2003.5, 2005])
def test_refuse_ambiguous_calendar_gaps_and_accept_explicit_observed_wave_numbers(year):
    df = panel("ordinary")
    if year == 2005:
        df.loc[df.year >= year, "year"] += 1
    else:
        df.year = df.year.astype(float)
        df.loc[df.year == 2003, "year"] = year
    with pytest.raises(ValueError, match="DCDH_IRREGULAR_TIME.*year.*wave"):
        calculate(df)
    df.year = df.year.rank(method="dense")
    assert calculate(df)["event_study"]["estimate"] == [0, 0, 1, 1, 1]


def test_empty_support_is_a_refusal_instead_of_a_completed_null_fit(tmp_path):
    df = panel("ordinary")
    df = df[df.id < 20]
    with pytest.raises(ValueError, match="DCDH_NO_COMMON_SUPPORT.*year.*y.*d"):
        calculate(df)
    root, status = workflow(tmp_path, df)
    assert status == "failed" and "DCDH_NO_COMMON_SUPPORT" in (root / "errors.json").read_text()
    assert not (root / "model_results/dcdh_1.json").exists()


def test_singleton_cell_does_not_claim_zero_within_group_variance():
    result = calculate(panel("singleton"))
    assert result["event_study"]["estimate"][-1] == (5.5 - 2 * 10) / 11
    np.testing.assert_allclose(result["event_study"]["se"],
                               [.43813310511525877, .21906655255762938, .45322013821762785,
                                .61714068483755313, .82697297266637493], rtol=0, atol=1e-13)
    assert any("pooled" in warning for warning in result["warnings"])


def test_placebo_requires_the_controls_at_the_paired_effect_and_cluster_degrees_are_counted():
    df = panel("ordinary")
    df.loc[(df.id == 22) & (df.year == 2005), "y"] = np.nan
    rows = calculate(df)["event_study"]
    assert rows["estimate"][1] == pytest.approx(1 / 36, abs=1e-14)
    assert rows["se"][1] == pytest.approx(.15764694339431654, abs=1e-14)
    df = panel("ordinary")
    df["cl"] = df.id % 6
    path = normalize_treatment_path(df, entity="id", time="year", y="y", treatment="d")
    out = run_dcdh(path, cluster_var="cl", B=40)
    assert out["event_study"]["se"][-1] == pytest.approx(.28460498941515411, abs=1e-14)
    path.frame.loc[0, "cl"] = 1
    with pytest.raises(ValueError, match="cl.*id"):
        run_dcdh(path, cluster_var="cl", B=40)


def test_older_method_remains_byte_compatible_with_v5(monkeypatch):
    from workbench.contracts.model import result_versions

    monkeypatch.setattr(result_versions, "CURRENT_FIT_POLICY", 5)
    result = calculate(panel("late"))
    assert result["event_study"]["n_switchers"] == [20, 20, 20, 10, 10]
    assert result["overall_att"]["estimate"] == -.75
    assert result["overall_att"]["se"] == .3091560857885819
    assert "method_version" not in result["metadata"]


def test_distinct_large_integer_dates_cannot_hide_a_missing_period():
    df = panel("ordinary")
    df.year = df.year + 2**52
    df.loc[df.year >= 2**52 + 2005, "year"] += 1
    with pytest.raises(ValueError, match="DCDH_IRREGULAR_TIME.*year"):
        calculate(df)


@pytest.mark.parametrize("column", ["y", "year", "d"])
def test_nonfinite_observations_are_not_support(column):
    df = panel("ordinary")
    df[column] = df[column].astype(float)
    df.loc[0, column] = np.inf
    with pytest.raises(ValueError, match=column):
        calculate(df)


def test_each_placebo_explains_missing_pre_periods_and_uses_a_supported_cohort():
    df = panel("ordinary")
    df = df.loc[~((df.id < 10) & (df.year == 2000))]
    result = calculate(df)
    assert result["event_study"]["n_switchers"] == [10, 20, 20, 20, 20]
    assert any("placebo" in item.lower() and "2003" in item for item in result["warnings"])


def test_consecutive_waves_permit_one_independent_control():
    out = calculate(panel("ordinary").query("id <= 20"))
    assert out["event_study"]["estimate"][-1] == 2.5
    assert out["event_study"]["se"][-1] == pytest.approx(2.4097340479435037, abs=1e-13)
    assert out["diagnostics"]["risk_set_by_ell"][-1]["n_controls"] == 1


@pytest.mark.parametrize("start", [2**53, 2**63 + 20, -2**63])
def test_order_and_fit_use_exact_wave_indices_even_when_time_labels_cannot_be_doubles(start):
    df = panel("late")
    df.year = pd.Series([start + (year - 2000) for year in df.year])
    norm = normalize_treatment_path(df, entity="id", time="year", y="y", treatment="d")
    assert int(norm.frame["_dcdh_first_switch"].iloc[0]) == start + 3
    result = run_dcdh(norm, cluster_var=None, B=40)
    assert result["event_study"]["estimate"] == [0, 0, 1, 1, 1]
    assert str(start + 8) in result["warnings"][0]
