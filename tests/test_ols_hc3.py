"""HC3 for OLS: agreement with R and Stata, its refusal, and where it is the default.

References: tests/fixtures/ols_hc3 (R sandwich::vcovHC and Stata regress, vce(hc3)).
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from workbench.artifacts import read_json
from workbench.contracts.model.execution_profile import with_new_analysis_covariance
from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
from workbench.contracts.model.inference_kernel import kernel_relative_path
from workbench.contracts.model.ols import OLS_COVARIANCE_ESTIMATORS, OLS_COVARIANCE_VALUES
from workbench.econometrics.runner import run_ols
from workbench.engine.capabilities import build_capabilities
from workbench.lineage.run_inputs import read_run_inputs
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.run_request import bind_run_model
from workbench.services.run_service import _prepare_form

FIXTURES = Path(__file__).parent / "fixtures" / "ols_hc3"
R = json.loads((FIXTURES / "reference_r.json").read_text())["cases"]
STATA = json.loads((FIXTURES / "reference_stata.json").read_text())["cases"]
DATA = pd.read_csv(FIXTURES / "data.csv")
COMPLETE = DATA.dropna(subset=["y", "x1", "x2"])
SETTINGS = {
    "numeric": (["x1", "x2"], None, DATA),
    "categorical": (["x1", "x2", "g"], None, DATA),
    "frequency": (["x1", "x2", "g"], {"kind": "frequency", "column": "fw"}, COMPLETE),
    "analysis": (["x1", "x2", "g"], {"kind": "analysis", "column": "aw"}, DATA),
    "omitted": (["x1", "x2", "x3"], None, DATA),
    "near_collinear": (["x1", "near", "x2"], None, DATA),
    "small": (["x1", "x2"], None, DATA.iloc[:12]),
}
STATA_NAMES = {"(Intercept)": "_cons", "Intercept": "_cons", "gb": "2.gn", "gc": "3.gn",
               "C(Q('g'))[T.b]": "2.gn", "C(Q('g'))[T.c]": "3.gn"}


def _fit(setting: str, covariance: str = "hc3") -> dict:
    x, weights, frame = SETTINGS[setting]
    result, _ = run_ols(frame, "y", x, False, "ols_1", categorical_x={"g"} & set(x),
                        covariance=covariance, weights=weights)
    return result


def _named(terms) -> dict:
    return {STATA_NAMES.get(term, term): value for term, value in terms}


@pytest.mark.parametrize("setting", SETTINGS)
def test_hc3_matches_r_and_stata(setting: str) -> None:
    result = _fit(setting)
    reference = R[setting]
    tolerance = 1e-6 if setting == "near_collinear" else 1e-12
    r_rows = _named((term, {key: reference[key][i] for key in ("estimate", "std_error", "ci_low")})
                    for i, term in enumerate(reference["terms"]))
    ours = _named(result["coefficients"].items())
    assert result["covariance_estimator"] == "HC3"
    assert set(ours) == set(r_rows)
    assert result["nobs"] == reference["nobs"] == STATA[setting]["nobs"]
    assert result["covariance_evidence"]["effective_df"] == reference["df"] == STATA[setting]["df"]
    for term, row in ours.items():
        expected = [r_rows[term]]
        if setting != "omitted":
            expected.append(STATA[setting]["terms"][term])
        for other in expected:
            assert row["estimate"] == pytest.approx(other["estimate"], rel=tolerance)
            assert row["std_error"] == pytest.approx(other["std_error"], rel=tolerance)
            assert row["ci_lower"] == pytest.approx(other["ci_low"], rel=1e-5, abs=1e-5 * other["std_error"])


@pytest.mark.parametrize("setting", SETTINGS)
def test_the_covariance_choice_leaves_the_coefficients_bit_identical(setting: str) -> None:
    def estimates(covariance):
        return [row["estimate"] for row in _fit(setting, covariance)["coefficients"].values()]

    assert estimates("hc3") == estimates("robust") == estimates("unadjusted")


def test_hc3_stays_accurate_when_predictors_are_nearly_collinear() -> None:
    from decimal import Decimal, getcontext

    getcontext().prec = 60
    rng = np.random.default_rng(3)
    x1 = rng.normal(size=40)
    x2 = x1 + 1e-6 * rng.normal(size=40)
    y = x1 + rng.normal(size=40)
    result, _ = run_ols(pd.DataFrame({"y": y, "x1": x1, "x2": x2}), "y", ["x1", "x2"], False, "ols_1",
                        covariance="hc3")
    design = [[Decimal(1), Decimal(float(a)), Decimal(float(b))] for a, b in zip(x1, x2)]
    size = range(3)
    gram = [[sum(row[i] * row[j] for row in design) for j in size] + [Decimal(int(i == j)) for j in size] for i in size]
    for i in size:
        pivot = gram[i][i]
        gram[i] = [value / pivot for value in gram[i]]
        for j in size:
            if j != i:
                factor = gram[j][i]
                gram[j] = [a - factor * b for a, b in zip(gram[j], gram[i])]
    inverse = [row[3:] for row in gram]
    pull = [[sum(inverse[i][j] * row[j] for j in size) for i in size] for row in design]
    beta = [sum(p[i] * Decimal(float(v)) for p, v in zip(pull, y)) for i in size]
    total = Decimal(0)
    for row, p, v in zip(design, pull, y):
        residual = Decimal(float(v)) - sum(a * b for a, b in zip(row, beta))
        total += (p[1] * residual / (1 - sum(a * b for a, b in zip(row, p)))) ** 2
    assert result["coefficients"]["x1"]["std_error"] == pytest.approx(float(total.sqrt()), rel=1e-8)


@pytest.mark.parametrize(("weights", "row"), [(None, "7"), ({"kind": "frequency", "column": "fw"}, "7")])
def test_a_row_that_fits_itself_is_named_and_the_choices_are_given(weights, row) -> None:
    frame = pd.DataFrame({"y": np.arange(12.0) ** 1.3, "x": np.arange(12.0) % 5, "fw": 1,
                          "g": ["a"] * 6 + ["solo"] + ["b"] * 5})
    with pytest.raises(ValueError, match="OLS_HC3_UNDEFINED") as caught:
        run_ols(frame, "y", ["x", "g"], False, "ols_1", categorical_x={"g"}, covariance="hc3", weights=weights)
    message = str(caught.value)
    assert f"data row {row}." in message
    assert "robust (HC1)" in message and "unadjusted" in message and "Merge that category" in message
    kept, _ = run_ols(frame, "y", ["x", "g"], False, "ols_1", categorical_x={"g"}, covariance="robust")
    assert kept["covariance_estimator"] == "HC1"


def test_every_offered_covariance_names_its_estimator() -> None:
    assert set(OLS_COVARIANCE_ESTIMATORS) == set(OLS_COVARIANCE_VALUES)
    others = {name: c for name, c in MODEL_FAMILY_CONTRACTS.items() if name != "ols"}
    assert not any(c.new_analysis_covariance or (c.allows_covariance and "hc3" in c.genesis_covariances)
                   for c in others.values())


def _run(tmp_path, name, **options):
    project = create_project(tmp_path, name)
    result = run_workflow(project.root, [FIXTURES / "data.csv"], mode="auto", y="y", x=["x1", "x2"], **options)
    return project.root / "runs" / result["run_id"]


@pytest.mark.parametrize("model_type", ["ols", "auto"])
def test_a_new_run_that_names_no_covariance_uses_hc3_and_records_it(tmp_path, model_type) -> None:
    root = _run(tmp_path, model_type, model_type=model_type)
    inputs = read_run_inputs(root)
    assert inputs["form"]["covariance"] == "hc3"
    assert inputs["contract_summary"]["covariance_explicit"] is False
    assert read_json(root / kernel_relative_path("ols_1"))["covariance_estimator"] == "HC3"
    decisions = json.loads((root / "graph.json").read_text())["nodes"]["model:ols_1"]["decision_points"]
    chosen = next(d for d in decisions if d["decision_id"] == "ols_default_robust_se")
    assert (chosen["selected"], chosen["source"]) == ("HC3", "system_default")
    assert "HC3" in (root / "reports" / "report.html").read_text()


def test_a_rerun_of_a_run_that_named_no_covariance_keeps_hc1() -> None:
    saved = {"model_type": "ols", "y": "y", "x": '["x1"]', "covariance": ""}
    rerun = _prepare_form(dict(saved), "source", None, {}, source_inputs={"form": saved})
    fresh = _prepare_form(dict(saved), None, None, {}, new_analysis=True)
    assert rerun.form["covariance"] == "" and rerun.evidence["contract_summary"]["covariance"] == "robust"
    assert fresh.form["covariance"] == "hc3" and fresh.evidence["contract_summary"]["covariance"] == "hc3"


@pytest.mark.parametrize(("model", "covariance", "fields", "expected"), [
    ("ols", "", {}, "hc3"),
    ("ols", "robust", {}, "robust"),
    ("ols", "", {"frequency_weight": "w"}, "hc3"),
    ("ols", "", {"survey_psu_col": "psu"}, "hc3"),
    ("ols", "", {"survey_psu_col": "psu", "sampling_weight": "w"}, ""),
    ("ols", "", {"estimation_engine": "v2"}, ""),
    ("logit", "", {}, ""),
    ("iv_2sls", "", {}, ""),
    ("panel_ols", "", {}, "clustered"),
])
def test_only_a_new_ols_request_without_its_own_variance_gets_the_default(model, covariance, fields, expected) -> None:
    from workbench.contracts.model.result_versions import applying_fit_policy

    with applying_fit_policy({}):
        assert bind_run_model(model, covariance, {}, new_analysis=fields).covariance == expected
    current = "" if fields.get("survey_psu_col") else expected
    assert bind_run_model(model, covariance, {}, new_analysis=fields).covariance == current


@pytest.mark.parametrize(("spec", "expected"), [
    ({}, "hc3"),
    ({"covariance": "unadjusted"}, "unadjusted"),
    ({"model_options": {"covariance": "hac", "time_order": "t"}}, None),
    ({"estimation_engine": "v2"}, None),
    ({"model_family": "logit"}, None),
    ({"branches": [{"covariance": "robust"}]}, None),
    ({"branches": [{"covariance": "robust"}, {}]}, "hc3"),
])
def test_a_composed_model_step_states_the_covariance_it_will_use(spec, expected) -> None:
    step = {"operation_id": "model.genesis", "spec": {"model_family": "ols", "branches": [{}], **spec}}
    composed, = with_new_analysis_covariance([step])
    assert composed["spec"].get("covariance") == expected


def test_forms_start_at_hc3_and_the_rerun_editor_at_the_saved_meaning() -> None:
    def control(entry, **kwargs):
        model = next(m for m in build_capabilities(**kwargs)["model_types"] if m["key"] == entry)
        return next(p for p in model["params"] if p["key"] == "covariance")

    assert control("ols")["value"] == control("auto")["value"] == "hc3"
    assert control("ols", for_rerun=True)["value"] == "robust"
    assert control("iv_2sls")["value"] == "robust" and "hc3" not in control("iv_2sls")["options"]


@pytest.mark.parametrize(("restricted", "expected"), [("step:small:main", None), ("model:ols_1", "hc3")])
def test_a_likelihood_ratio_plan_keeps_the_model_based_variance_it_needs(restricted, expected) -> None:
    fits = [{"step_id": name, "operation_id": "model.genesis", "spec": {"model_family": "ols", "branches": [{}]}}
            for name in ("small", "other")]
    test = {"step_id": "lr", "operation_id": "postestimation.lr",
            "spec": {"model_ref": "model:ols_1", "restricted_model_ref": restricted}}
    small, other, _ = with_new_analysis_covariance([*fits, test])
    assert small["spec"].get("covariance") == expected and other["spec"]["covariance"] == "hc3"


def test_a_two_period_design_reports_the_standard_error_it_names() -> None:
    from tests.test_research_intents import DID, data
    from workbench.research_intents import DESIGNS

    steps, _ = DESIGNS["difference_in_differences"].build(
        {**DID, "control_group": "B", "pre_period": "before"}, None, data())
    fit = next(step for step in steps if step["operation_id"] == "model.genesis")
    assert with_new_analysis_covariance([fit])[0]["spec"]["covariance"] == "unadjusted"


def test_a_default_hc3_model_can_be_compared_with_clustered_errors(tmp_path) -> None:
    root = _run(tmp_path, "source", model_type="ols")
    contract = read_json(root / "model_results" / "ols_1.json")
    assert contract["source_eligible"] is True and contract["covariance"] == "hc3"


@pytest.mark.parametrize("model_type", ["ols", "auto"])
def test_a_refused_default_never_becomes_another_standard_error(tmp_path, model_type) -> None:
    rows = "".join(f"{i * 3 % 17 + i},{i * 7 % 11},{'solo' if i == 7 else 'ab'[i % 2]}\n" for i in range(1, 41))
    source = tmp_path / "solo.csv"
    source.write_text("y,x,g\n" + rows)
    project = create_project(tmp_path, "solo")
    result = run_workflow(project.root, [source], mode="auto", y="y", x=["x", "g"], model_type=model_type)
    root = project.root / "runs" / result["run_id"]
    assert result["status"] == "failed" and not (root / "model_results" / "ols_1.json").exists()
    blocker = next(i for i in read_json(root / "errors.json")["issues"] if i["severity"] == "BLOCKER")
    assert "data row 7." in blocker["message"] and "robust (HC1)" in blocker["message"]


def test_an_automatic_model_that_falls_back_to_ols_keeps_the_recorded_estimator(tmp_path) -> None:
    source = tmp_path / "separated.csv"
    source.write_text("y,x\n" + "".join(f"{int(i > 20)},{i}\n" for i in range(1, 41)))
    project = create_project(tmp_path, "separated")
    result = run_workflow(project.root, [source], mode="auto", y="y", x=["x"], model_type="auto")
    root = project.root / "runs" / result["run_id"]
    assert result["status"] == "completed"
    assert read_json(root / "model_results" / "ols_1.json")["covariance_estimator"] == "HC3"
