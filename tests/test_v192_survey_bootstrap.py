"""The stratified bootstrap of a survey design, against R survey and the linearization variance."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tests.test_survey_design_wiring_v187 import create_project, read_json, run_workflow
from workbench.engine.stages.estimation_survey import _survey_estimator_for
from workbench.report_view_model import _survey_design_facts
from workbench.survey import replicates
from workbench.survey.design import SurveyDesign
from workbench.survey.engine import estimate_with_design
from workbench.survey.errors import SurveyEngineError

FIXTURES = Path(__file__).parent / "fixtures" / "survey"
ORACLE = json.loads((FIXTURES / "oracle_bootstrap.json").read_text(encoding="utf-8"))
MONTE_CARLO = 4 * (1 / (2 * replicates.BOOTSTRAP_REPLICATES) + 1 / (2 * ORACLE["replicates"])) ** 0.5


def _data():
    data = pd.read_csv(FIXTURES / "design.csv")
    return data.assign(count=data["y"].abs().round())


def _design(frame=None, **options):
    options = {"weight": "weight", "strata": "stratum", "psu": "psu", **options}
    return SurveyDesign(_data() if frame is None else frame, **options)


def _errors(design, model="ols", outcome="y", method="replicate"):
    return estimate_with_design(design, _survey_estimator_for(model, outcome, ["x1", "x2"]), method=method,
                                replicate_type="bootstrap" if method == "replicate" else None).standard_errors


@pytest.mark.parametrize("model,outcome,oracle", [("ols", "y", "gaussian"), ("poisson", "count", "poisson")])
def test_standard_errors_agree_with_r_within_their_random_error(model, outcome, oracle):
    errors = _errors(_design(), model, outcome)
    assert [errors[term] for term in ("(Intercept)", "x1", "x2")] == pytest.approx(ORACLE[oracle], rel=MONTE_CARLO)


@pytest.mark.parametrize("units", [2, 3, 5, 12])
def test_weights_are_multiples_of_n_over_n_minus_one_and_keep_the_total(units):
    frame = pd.DataFrame({"w": np.linspace(1.0, 3.0, units), "u": [f"u{index:02}" for index in range(units)]})
    weights, scales = replicates.build_replicates(SurveyDesign(frame, weight="w", psu="u"), "bootstrap")
    draws = weights / frame["w"].to_numpy()[:, None] * (units - 1) / units
    assert weights.shape[1] == len(scales) == replicates.BOOTSTRAP_REPLICATES
    assert draws == pytest.approx(np.round(draws), abs=1e-12)
    assert (draws >= 0).all() and draws.sum(axis=0) == pytest.approx(units - 1)
    assert weights.mean(axis=1) == pytest.approx(frame["w"], rel=0.15)
    if units == 5:
        assert set(np.round(weights / frame["w"].to_numpy()[:, None], 12).ravel()) <= set(ORACLE["factors_of_five_units"])


def test_the_order_of_the_rows_does_not_change_the_answer():
    plain = _errors(_design())
    shuffled = _errors(_design(_data().sample(frac=1.0, random_state=9)))
    assert shuffled == pytest.approx(plain, rel=1e-9)


@pytest.mark.parametrize("column,code", [("stratum", "SURVEY_DESIGN_VALUES_MISSING"), ("psu", "SURVEY_DESIGN_VALUES_MISSING")])
def test_rows_without_a_unit_are_refused_by_column(column, code):
    frame = _data()
    frame[column] = frame[column].astype(object)
    frame.loc[[3, 40], column] = None
    with pytest.raises(SurveyEngineError, match=f"{code}: 2 rows have no value in '{column}'"):
        replicates.build_replicates(_design(frame), "bootstrap")


def test_a_stratum_with_one_unit_is_refused_by_name():
    frame = pd.DataFrame({"w": [1.0] * 5, "s": ["a", "a", "b", "b", "alone"], "u": [1, 2, 1, 2, 1]})
    with pytest.raises(SurveyEngineError, match="SURVEY_LONELY_PSU: stratum 'alone' has a single PSU"):
        replicates.build_replicates(SurveyDesign(frame, weight="w", strata="s", psu="u"), "bootstrap")


def test_one_replicate_that_cannot_be_fitted_refuses_the_variance_and_names_the_way_out():
    frame = _data()
    frame["rare"] = (frame["psu"] == frame["psu"].iloc[0]).astype(float) * (frame["stratum"] == frame["stratum"].iloc[0])
    estimator = _survey_estimator_for("ols", "y", ["x1", "rare"])
    with pytest.raises(SurveyEngineError, match="SURVEY_REPLICATE_FAILURE_RATE_EXCEEDED") as refused:
        estimate_with_design(_design(frame), estimator, method="replicate", replicate_type="bootstrap")
    assert "UnidentifiedReplicate" in str(refused.value) and "linearization" in str(refused.value)
    assert estimate_with_design(_design(frame), estimator, method="linearization").standard_errors["x1"] > 0


def test_a_run_records_the_number_of_replicates_and_the_seed_and_repeats_exactly(tmp_path):
    saved = []
    for name in ("first", "second"):
        project = create_project(tmp_path, name)
        source = tmp_path / f"{name}.csv"
        _data().to_csv(source, index=False)
        run = run_workflow(project.root, [source], mode="auto", model_type="ols", y="y", x=["x1", "x2"],
                           sampling_weight="weight", survey_strata_col="stratum", survey_psu_col="psu",
                           survey_replicate_type="bootstrap")
        assert run["status"] == "completed"
        saved.append(read_json(project.root / "runs" / run["run_id"] / "model_results" / "ols_1.json"))
    design = saved[0]["survey_design"]
    assert (design["replicate_type"], design["replicates_attempted"], design["replicates_failed"], design["replicate_seed"]) == (
        "bootstrap", replicates.BOOTSTRAP_REPLICATES, 0, replicates.BOOTSTRAP_SEED)
    assert saved[0]["coefficients"] == saved[1]["coefficients"]
    facts = " ".join(_survey_design_facts(project.root / "runs" / run["run_id"]))
    assert "bootstrap (2,000 replicates, seed 20260805) over" in facts
