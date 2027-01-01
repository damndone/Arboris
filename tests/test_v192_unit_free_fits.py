"""A predictor's unit does not change what a model says.

Measured on 4032d5998 with one predictor multiplied by a power of ten: OLS lost its standard errors at 1e12 and
every other coefficient at 1e15, panel and DID standard errors were wrong from 1e8, quantile and ordered logit
from 1e6, Poisson completed with empty coefficients from 1e5, and tiny values broke Cox, multinomial and the
propensity fit of staggered DID. R's lm and exact arithmetic do not change.
"""
from __future__ import annotations

from fractions import Fraction
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import statsmodels.formula.api as smf

from workbench.column_types import LOSSY, applying
from workbench.econometrics.fit_support import column_scales, least_squares, noting_rescaled_terms
from workbench.econometrics.runner import run_cs_did, run_iv_2sls, run_ols, run_panel_ols
from workbench.orchestrator import run_workflow
from workbench.projects import create_project

ROWS = 600
UNIT_FREE = {"odds_ratio", "odds_ratios", "irr", "hazard_ratio", "hazard_ratios", "relative_risk_ratios", "iterations",
             "irr_ci_lower", "irr_ci_upper", "efficient_information", "score", "residual_summary"}


def _panel(unit: float) -> pd.DataFrame:
    rng = np.random.default_rng(11)
    firm, year = np.repeat(np.arange(60), 10), np.tile(np.arange(2010, 2020), 60)
    size, wealth, noise = rng.normal(size=ROWS), rng.lognormal(0, .6, ROWS), rng.normal(size=ROWS)
    index = .3 * size + .4 * wealth - .4
    return pd.DataFrame({
        "firm": firm, "year": year, "size": size, "gdp": wealth * unit, "outcome": 1 + .5 * size + wealth + noise,
        "chosen": (rng.random(ROWS) < 1 / (1 + np.exp(-index))).astype(int),
        "visits": rng.poisson(np.exp(.1 + .2 * size + .2 * wealth)),
        "grade": np.clip(np.round(index + rng.logistic(size=ROWS) + 2), 1, 4).astype(int),
        "mode": rng.integers(0, 3, ROWS), "wait": rng.exponential(np.exp(-.3 * wealth)) + .01,
        "ended": (rng.random(ROWS) < .8).astype(int), "treated": firm % 2, "after": (year >= 2015).astype(int),
        "exposure": 1.0 + firm % 12,
    })


FAMILIES = {
    "ols": ("outcome", {}),
    "ols clustered": ("outcome", {"entity_col": "firm", "covariance": "clustered"}),
    "panel_ols": ("outcome", {"entity_col": "firm", "time_col": "year"}),
    "did": ("outcome", {"entity_col": "firm", "time_col": "year", "did_mode": "two_by_two",
                        "did_treat_col": "treated", "did_post_col": "after"}),
    "logit": ("chosen", {}), "probit": ("chosen", {}), "poisson": ("visits", {}), "glm:poisson": ("visits", {}),
    "poisson rate": ("visits", {}),
    "glm:binomial": ("chosen", {}), "multinomial_logit": ("mode", {}), "ordinal_logit": ("grade", {}),
    "quantile_regression": ("outcome", {}), "survival_cox": ("wait", {"model_options": {"event_column": "ended"}}),
}


SOLVER_TOLERANCE = {"ordinal_logit": (1e-2, 1e-3), "quantile_regression": (3e-2, 1e-5)}


def _numbers(value, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            if key not in UNIT_FREE:
                yield from _numbers(item, (*path, str(key)))
    elif isinstance(value, list):
        for position, item in enumerate(value[:25]):
            yield from _numbers(item, (*path, str(position)))
    elif isinstance(value, float):
        yield path, value


def _fitted(tmp_path, family: str, unit: float) -> tuple[dict, list]:
    outcome, options = FAMILIES[family]
    project = create_project(tmp_path, f"unit{unit:g}".replace("-", "m").replace("+", ""))
    source = tmp_path / f"{unit:g}.parquet"
    _panel(unit).to_parquet(source, index=False)
    result = run_workflow(project.root, [source], mode="auto", y=outcome,
                          x=["size", "gdp", *(["exposure"] if family == "poisson rate" else [])],
                          model_type=family.split()[0], **options)
    run = project.root / "runs" / result["run_id"]
    issues = json.loads((run / "errors.json").read_text())["issues"] if (run / "errors.json").exists() else []
    assert result["status"] == "completed", issues
    numbers = {}
    for path in sorted((run / "model_results").glob("*.json")):
        numbers.update({(path.name, *name): number for name, number in _numbers(json.loads(path.read_text()))})
    if family == "quantile_regression":
        numbers = {name: number for name, number in numbers.items() if name[-1] != "p_value"}
    return numbers, [issue["evidence"]["columns"] for issue in issues if issue["code"] == "COLUMNS_RESCALED_FOR_FIT"]


@pytest.mark.parametrize("family", FAMILIES)
def test_no_reported_number_depends_on_a_predictors_unit(tmp_path, family):
    ordinary, noted = _fitted(tmp_path, family, 1.0)
    assert noted == [] and len(ordinary) > 10
    relative, absolute = SOLVER_TOLERANCE.get(family, (1e-4, 1e-7))
    for unit in (1e-6, 1e6, 1e12):
        numbers, noted = _fitted(tmp_path, family, unit)
        assert noted in ([], [["gdp"]])
        assert set(numbers) == set(ordinary)
        for name, expected in ordinary.items():
            nearest = min((numbers[name] * unit ** power for power in (0, 1, 2)), key=lambda each: abs(each - expected))
            assert nearest == pytest.approx(expected, rel=relative, abs=absolute, nan_ok=True), (unit, name)


def _exact_least_squares(columns: list[np.ndarray], outcome: np.ndarray) -> list[float]:
    rows = [[Fraction(float(value)) for value in column] for column in columns]
    target = [Fraction(float(value)) for value in outcome]
    system = [[sum(a * b for a, b in zip(left, right)) for right in rows] + [sum(a * b for a, b in zip(left, target))]
              for left in rows]
    for pivot in range(len(system)):
        lead = system[pivot][pivot]
        system[pivot] = [value / lead for value in system[pivot]]
        for other in range(len(system)):
            if other != pivot:
                factor = system[other][pivot]
                system[other] = [value - factor * base for value, base in zip(system[other], system[pivot])]
    return [float(row[-1]) for row in system]


REFERENCE = Path(__file__).parent / "fixtures" / "column_types"
TERMS = {"(Intercept)": "Intercept", "_cons": "Intercept", "size": "size", "big": "big",
         "visit_date": "visit_date", "day": "visit_date",
         "code401": "C(Q('code'))[T.401]", "2.code_n": "C(Q('code'))[T.401]",
         "codeE11": "C(Q('code'))[T.E11]", "3.code_n": "C(Q('code'))[T.E11]",
         "zip10001": "C(Q('zip'))[T.10001]", "2.zip_n": "C(Q('zip'))[T.10001]",
         "zip94110": "C(Q('zip'))[T.94110]", "3.zip_n": "C(Q('zip'))[T.94110]"}


@pytest.mark.parametrize("package", ("r", "stata"))
def test_a_date_padded_codes_and_a_huge_predictor_equal_r_and_stata(tmp_path, package):
    project = create_project(tmp_path, "reference")
    fits = []
    for covariance in ("unadjusted", "hc3"):
        result = run_workflow(project.root, [REFERENCE / "data.csv"], mode="auto", y="outcome", model_type="ols",
                              x=["size", "code", "zip", "visit_date", "big"], covariance=covariance)
        run = project.root / "runs" / result["run_id"]
        fits.append(json.loads((run / "model_results" / "ols_1.json").read_text())["coefficients"])
    lines = (REFERENCE / f"reference_{package}.txt").read_text().split("\n")
    rows = [line.split() for line in lines if line.strip()]
    assert len(rows) == len(fits[0]) == 8
    for name, estimate, classic, hc3 in rows:
        term = TERMS[name]
        assert fits[0][term]["estimate"] == pytest.approx(float(estimate), rel=1e-10)
        assert fits[0][term]["std_error"] == pytest.approx(float(classic), rel=1e-10)
        assert fits[1][term]["std_error"] == pytest.approx(float(hc3), rel=1e-10)


@pytest.mark.parametrize("unit", (1e9, 1e12, 1e15))
def test_ols_on_a_large_predictor_equals_exact_arithmetic(unit):
    frame = _panel(unit)
    exact = _exact_least_squares([np.ones(ROWS), frame["size"].to_numpy(), frame["gdp"].to_numpy()],
                                 frame["outcome"].to_numpy())
    _, fitted = run_ols(frame, "outcome", ["size", "gdp"], True, "ols_1")
    np.testing.assert_allclose(np.asarray(fitted.params), exact, rtol=1e-11)


def test_an_empty_covariate_has_a_scale_of_one():
    assert column_scales(np.empty((0, 2))).tolist() == [1.0, 1.0]
    assert column_scales(np.array([[np.nan, 0.0], [np.nan, 0.0]])).tolist() == [1.0, 1.0]


def test_an_accurate_fit_is_returned_as_statsmodels_computed_it():
    frame = _panel(1e4)
    ours, plain = (fit(smf.ols("outcome ~ size + gdp", frame)) for fit in (least_squares, lambda model: model.fit()))
    assert np.array_equal(np.asarray(ours.params), np.asarray(plain.params))
    assert np.array_equal(np.asarray(ours.cov_params()), np.asarray(plain.cov_params()))


def test_a_run_made_under_the_first_rule_keeps_its_numbers():
    frame = _panel(1e12)
    plain = smf.ols("outcome ~ size + gdp", frame).fit()
    with applying(LOSSY), noting_rescaled_terms() as noted:
        fitted = least_squares(smf.ols("outcome ~ size + gdp", frame))
    assert np.array_equal(np.asarray(fitted.params), np.asarray(plain.params)) and not noted


def test_a_redundant_large_predictor_is_still_omitted():
    frame = _panel(1e13).assign(double=lambda data: 2 * data["gdp"])
    result, _ = run_ols(frame, "outcome", ["size", "gdp", "double"], True, "ols_1")
    assert [entry["variable"] for entry in result["omitted_terms"]] == ["double"]


def test_a_size_the_solver_cannot_use_is_named_instead_of_called_redundant():
    frame = _panel(1e14).assign(shifter=lambda data: data["gdp"] * (1 + .1 * np.sin(np.arange(ROWS))))
    with pytest.raises(ValueError, match="PREDICTOR_OUT_OF_RANGE: 'gdp'"):
        run_panel_ols(frame, "outcome", ["size", "gdp"], "firm", "year", "panel_ols_1")
    with pytest.raises(ValueError, match="PREDICTOR_OUT_OF_RANGE: 'gdp'"):
        run_iv_2sls(frame, "outcome", ["size"], ["gdp"], ["shifter"], "iv_2sls_1")
    with pytest.raises(ValueError, match="PANEL_RANK_DEFICIENT"):
        run_panel_ols(_panel(1.0).assign(double=lambda data: 2 * data["gdp"]), "outcome", ["gdp", "double"],
                      "firm", "year", "panel_ols_1")


def test_staggered_did_does_not_depend_on_a_covariates_unit():
    from workbench.engine.did_spec import normalize_did_input

    cells = []
    for unit in (1.0, 1e-6, 1e9):
        frame = pd.read_csv("tests/fixtures/cs_did/panel.csv").assign(x1=lambda data: data["x1"] * unit)
        panel = normalize_did_input(frame, mode="cohort", entity="unit", time="period", y="y", cohort="first_treat")
        fit = run_cs_did(panel, control_group="never", est_method="dr", base_period="varying", anticipation=0,
                         covariates=["x1"], cluster_var=None, B=20)
        packet = fit[0] if isinstance(fit, tuple) else fit
        cells.append([number for path, number in _numbers(packet["att_gt"])])
    assert cells[0]
    for other in cells[1:]:
        np.testing.assert_allclose(other, cells[0], rtol=1e-8)


@pytest.mark.parametrize("family", ("panel_ols", "multinomial_logit", "ordinal_logit", "quantile_regression", "survival_cox"))
def test_a_family_that_reads_only_numbers_names_the_text_predictor(tmp_path, family):
    outcome, options = FAMILIES[family]
    project = create_project(tmp_path, "text")
    _panel(1.0).assign(code=np.array(["250", "401", "E11"])[np.arange(ROWS) % 3]).to_csv(tmp_path / "a.csv", index=False)
    result = run_workflow(project.root, [tmp_path / "a.csv"], mode="auto", y=outcome, x=["size", "code"],
                          model_type=family, **options)
    issues = json.loads((project.root / "runs" / result["run_id"] / "errors.json").read_text())["issues"]
    assert result["status"] == "failed"
    assert any("PREDICTOR_IS_TEXT: 'code' holds text such as 'E11'" in issue["message"] for issue in issues)
