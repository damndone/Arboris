"""No analysis reports an estimate or a standard error that its data leave undefined.

Measured on 230021255: a Poisson model with a group of zeros reported -43 with a standard error of 1.7e8, a survey-weighted
one -26.2 with a standard error of 0.22, and the jackknife counted a coefficient that a refit could not find as zero.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy.optimize import minimize

from test_v192_engine_versions import _rerun
from workbench.artifacts import read_json
from workbench.checks.fit_checks import NoFiniteEstimates, floor_rows, separating_columns, undefined_among, undefined_columns
from workbench.column_types import LOSSY, applying
from workbench.engine.packs.count_regression.runner import run_poisson
from workbench.engine.packs.glm_extensions.runtime import run_glm_extension
from workbench.engine.replicate_combine import run_survey_replicate_covariance
from workbench.engine.replicate_combine.errors import ReplicateCombineError
from workbench.engine.stages.estimation_survey import _survey_estimator_for
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.services.workflow_capability_adapters import WorkflowCapabilityAdapterError, _execute_auto_model
from workbench.survey.design import SurveyDesign
from workbench.survey.engine import estimate_with_design
from workbench.survey.errors import SurveyEngineError
from workbench.survey.replicates import BOOTSTRAP_REPLICATES

FIXTURE = Path(__file__).parent / "fixtures" / "survey" / "design.csv"
METHODS = [("linearization", None), ("replicate", "jackknife"), ("replicate", "brr"), ("replicate", "provided"), ("replicate", "bootstrap")]
REFITS = METHODS[1:]
COUNTS = [("poisson", "z"), ("poisson", "exposure"), ("negative_binomial", "z"), ("glm:poisson", "z")]


def _sample() -> pd.DataFrame:
    data = pd.read_csv(FIXTURE)
    one_unit = (data["psu"] == data["psu"].iloc[0]) & (data["stratum"] == data["stratum"].iloc[0])
    one_stratum = data["stratum"] == data["stratum"].iloc[0]
    halves = {f"half{at}": data["weight"] * 2 * (data.groupby("stratum")["psu"].rank("dense") == 1 + at) for at in (0, 1)}
    return data.assign(rare=one_unit * 1.0, inside=(data["x1"] > data["x1"].median()).astype(int), first=one_stratum * 1.0,
                       count=np.where(one_stratum, 0, data["y"].abs().round() + 1), **halves)


def _estimate(frame, x, method, kind, *, model="ols", y="y", **design):
    design = {"weight": "weight", "strata": "stratum", "psu": "psu", **design}
    if kind == "provided":
        design["replicate_weight_columns"] = ["half0", "half1"]
    return estimate_with_design(SurveyDesign(frame, **design), _survey_estimator_for(model, y, x), method=method, replicate_type=kind)


@pytest.mark.parametrize(("method", "kind"), REFITS)
def test_a_refit_without_a_unique_coefficient_refuses_the_variance_and_names_the_regressor(method, kind) -> None:
    with pytest.raises(SurveyEngineError, match="SURVEY_REPLICATE_FAILURE_RATE_EXCEEDED") as refused:
        _estimate(_sample(), ["x1", "rare"], method, kind)
    assert "Without their units rare has no unique coefficient" in str(refused.value) and "linearization" in str(refused.value)
    assert _estimate(_sample(), ["x1", "rare"], "linearization", None).standard_errors["rare"] > 0


@pytest.mark.parametrize(("method", "kind"), METHODS)
def test_a_regressor_that_is_constant_in_the_subpopulation_is_named(method, kind) -> None:
    frame = _sample()
    frame["same"] = frame["inside"] * 1.0
    with pytest.raises(SurveyEngineError, match="SURVEY_COEFFICIENT_UNDEFINED: same: .*widen the subpopulation"):
        _estimate(frame, ["x1", "same"], method, kind, subpop="inside == 1")


@pytest.mark.parametrize(("method", "kind"), METHODS)
@pytest.mark.parametrize("column", ["stratum", "psu", "weight"])
def test_a_row_outside_the_design_is_refused_by_column_in_every_method(method, kind, column) -> None:
    frame = _sample()
    frame[column] = frame[column].astype(object)
    frame.loc[[3, 40], column] = None
    with pytest.raises(SurveyEngineError, match=f"SURVEY_DESIGN_VALUES_MISSING: 2 rows have no value in '{column}'"):
        _estimate(frame, ["x1", "x2"], method, kind)


def test_text_without_a_character_is_no_unit() -> None:
    frame = _sample()
    frame["psu"] = frame["psu"].astype(str)
    frame.loc[3, "psu"] = "  "
    with pytest.raises(SurveyEngineError, match="1 row has no value in 'psu'"):
        _estimate(frame, ["x1", "x2"], "linearization", None)


@pytest.mark.parametrize(("method", "kind"), METHODS)
def test_a_survey_weighted_count_model_with_a_stratum_of_zeros_is_refused_by_name(method, kind) -> None:
    with pytest.raises(NoFiniteEstimates, match="separated by first"):
        _estimate(_sample(), ["x1", "first"], method, kind, model="poisson", y="count")


@pytest.mark.parametrize(("method", "kind"), METHODS[:4])
def test_a_survey_analysis_from_before_the_rule_keeps_its_numbers(method, kind) -> None:
    frame = _sample()
    now = _estimate(frame, ["x1", "x2"], method, kind)
    unplaced = frame.astype({"psu": object})
    unplaced.loc[[3, 40], "psu"] = None
    with applying(LOSSY):
        before = _estimate(frame, ["x1", "x2"], method, kind)
        assert before.estimates == now.estimates and before.standard_errors == now.standard_errors
        if kind == "jackknife":
            assert _estimate(frame, ["x1", "rare"], method, kind).standard_errors["rare"] == pytest.approx(1.4300, abs=5e-5)
        if kind != "brr":
            assert _estimate(unplaced, ["x1", "x2"], method, kind).standard_errors["x1"] > 0


def test_the_other_replicate_path_follows_the_same_rule() -> None:
    design = SurveyDesign(_sample(), weight="weight", strata="stratum", psu="psu")
    with pytest.raises(ReplicateCombineError):
        run_survey_replicate_covariance(design, _survey_estimator_for("ols", "y", ["x1", "rare"]), replicate_type="jackknife")
    result = run_survey_replicate_covariance(design, _survey_estimator_for("ols", "y", ["x1", "x2"]), replicate_type="bootstrap")
    assert f'"replicate_count": {BOOTSTRAP_REPLICATES}' in json.dumps(result)


def _table(folder: Path, *, separated: bool, third: str = "z") -> Path:
    rng = np.random.default_rng(3)
    n = 400
    x, group = rng.normal(size=n), rng.integers(0, 4, n)
    y = rng.negative_binomial(2, 1 / (1 + np.exp(0.4 + 0.3 * x) / 2))
    if separated:
        y[group == 3] = 0
    path = folder / "t.csv"
    pd.DataFrame({"x": x, "last": (group == 3) * 1, "y": y, third: rng.uniform(1, 3, n)}).to_csv(path, index=False)
    return path


def _run(folder: Path, source: Path, family: str):
    """A regressor named for an exposure is used as one."""
    root = create_project(folder, "p").root
    result = run_workflow(root, [source], mode="auto", model_type=family, y="y",
                          x=["x", "last", *({"exposure"} & set(pd.read_csv(source, nrows=0)))])
    return result["status"], root / "runs" / result["run_id"]


@pytest.mark.parametrize(("family", "third"), COUNTS)
def test_a_count_model_with_a_group_of_zeros_is_refused_by_name(tmp_path, family, third) -> None:
    status, run = _run(tmp_path, _table(tmp_path, separated=True, third=third), family)
    messages = " ".join(issue["message"] for issue in read_json(run / "errors.json")["issues"])
    assert status == "failed" and "separated by last, so maximum-likelihood estimates do not exist" in messages, messages


@pytest.mark.parametrize(("family", "third"), COUNTS)
def test_other_counts_give_the_same_bytes_as_before_the_rule(tmp_path, monkeypatch, family, third) -> None:
    source = _table(tmp_path, separated=False, third=third)
    status, new = _run(tmp_path, source, family)
    monkeypatch.setattr("workbench.checks.fit_checks.version_in_force", lambda: LOSSY)
    (tmp_path / "old").mkdir()
    old_status, old = _run(tmp_path / "old", source, family)
    assert status == old_status == "completed"
    packets = [path.relative_to(new) for path in (new / "model_results").rglob("*.json") if path.name.endswith("_1.json")]
    assert packets
    for path in packets:
        assert (new / path).read_bytes() == (old / path).read_bytes()
    assert any('"exposure_col": "exposure"' in (new / path).read_text() for path in packets) == (third == "exposure")


def test_a_saved_count_fit_to_separated_data_can_still_be_rerun(tmp_path) -> None:
    source = _table(tmp_path, separated=True, third="exposure")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("workbench.column_types.run_version", lambda _: LOSSY)
        status, old = _run(tmp_path, source, "poisson")
    assert status == "completed"
    sealed = json.loads((old / "run_inputs.json").read_text())
    del sealed["form"]["column_types_version"]
    (old / "run_inputs.json").write_text(json.dumps(sealed))
    first, again = (json.loads((run / "model_results" / "poisson_1.json").read_text()) for run in (old, _rerun(old, {})))
    for packet in (first, again):
        packet.pop("estimation_engine_versions", None)
    assert again == first and first["coefficients"]["last"]["std_error"] > 1000


@pytest.mark.parametrize("scale", [1e-9, 1.0, 1e9])
def test_the_name_does_not_depend_on_the_unit(scale) -> None:
    rng = np.random.default_rng(5)
    frame = pd.DataFrame({"x": rng.normal(size=200), "size of firm": (np.arange(200) % 4 == 0) * scale})
    frame["y"] = np.where(frame["size of firm"] > 0, 0, rng.poisson(2.0, 200))
    with pytest.raises(NoFiniteEstimates, match="separated by size of firm, so"):
        run_poisson(frame, "y", ["x", "size of firm"], "m")
    with pytest.raises(NoFiniteEstimates, match="every value of the outcome is zero"):
        run_poisson(frame.assign(y=0), "y", ["x"], "m")


@pytest.mark.parametrize("operation", ["glm.zero_inflated_poisson", "glm.zero_inflated_negative_binomial"])
@pytest.mark.parametrize(("part", "value"), [("zero part", 0), ("zero part", 1), ("count part", 0)])
def test_a_zero_inflated_model_names_the_part_and_the_regressor(operation, part, value) -> None:
    rng = np.random.default_rng(8)
    frame = pd.DataFrame({"x": rng.normal(size=400), "group": (np.arange(400) % 5 == 0) * 1.0})
    y = rng.poisson(3.0, 400) * (rng.random(400) > 0.3)
    y = np.where(frame["group"] == 1, 0 if value == 0 else np.maximum(y, 1), y)
    options = {"zero_predictor_columns": ["x"]} if part == "count part" else {}
    result = run_glm_extension(operation, y, frame, predictor_columns=["x", "group"], **options)["result"]
    assert result["status"] == "rejected"
    assert result["message"].startswith(f"GLM_SEPARATED: The {part}") and "separated by group" in result["message"]


def test_the_automatic_model_refuses_separated_counts() -> None:
    frame = pd.DataFrame({"y": [0, 0, 0, 0, 1, 2, 3, 1, 2], "g": [1, 1, 1, 1, 0, 0, 0, 0, 0], "x": [1, 2, 3, 4, 1, 2, 3, 4, 5]})
    request = {"operation_id": "auto", "column_bindings": {"outcome": "y", "features": ["g", "x"]}}
    with pytest.raises(WorkflowCapabilityAdapterError, match="separated by g"):
        _execute_auto_model(frame, request)


def _grows(design: np.ndarray, counts: np.ndarray) -> bool:
    """Whether the penalised Poisson estimates keep growing as the penalty goes to zero."""

    def objective(coefficients, penalty):
        mean = np.exp(np.minimum(design @ coefficients, 50))
        return (mean - counts * (design @ coefficients)).sum() + penalty * coefficients @ coefficients / 2, (
            design.T @ (mean - counts) + penalty * coefficients)

    sizes, coefficients = [], np.zeros(design.shape[1])
    for penalty in (1e-3, 1e-9):
        coefficients = minimize(objective, coefficients, args=(penalty,), jac=True, method="L-BFGS-B",
                                options={"maxiter": 20000, "maxfun": 50000, "ftol": 1e-16, "gtol": 1e-11}).x
        sizes.append(np.abs(coefficients).max())
    return sizes[1] > sizes[0] + 3


def test_the_check_on_counts_agrees_with_whether_penalised_estimates_grow_without_end() -> None:
    rng, answers = np.random.default_rng(2), []
    for index in range(200):
        n = int(rng.integers(10, 40))
        design = np.column_stack([np.ones(n), rng.integers(-2, 3, n), rng.random(n) < 0.3]).astype(float)
        counts = rng.poisson(0.7, n)
        if index % 2:
            counts = np.where(design[:, 2] == 1, 0, counts)
        if np.linalg.matrix_rank(design) < 3 or not counts.any():
            continue
        found = separating_columns(floor_rows, design, counts > 0) is not None
        assert found == _grows(design, counts), index
        answers.append(found)
    assert min(sum(answers), len(answers) - sum(answers)) > 30


def test_columns_without_a_unique_coefficient_are_found_for_any_rows_and_units() -> None:
    rng = np.random.default_rng(4)
    a, b = rng.normal(size=60), rng.normal(size=60)
    flag = (np.arange(60) < 5) * 1.0
    design = np.column_stack([np.ones(60), a, 1e9 * a + 3e9, b, flag])
    assert undefined_columns(design) == [1, 2]
    assert undefined_columns(design[:, [0, 1, 3, 4]]) == []
    assert undefined_columns(np.column_stack([np.ones(60), 2e9 + np.arange(60), b])) == []
    among = undefined_among(design[:, [0, 1, 3, 4]])
    assert among(np.arange(60) >= 5) == [3]
    assert among(np.arange(60) >= 4) == []
    assert among(np.arange(60) < 2) == [0, 1, 2, 3] == among(np.zeros(60, dtype=bool)) == [0, 1, 2, 3]
