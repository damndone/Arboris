"""No categorical model reports estimates that do not exist.

Measured on ed0ec21c2: of 1,500 generated samples the binomial GLM returned numbers on all 647 separated ones and
Probit on 168; the ordered and multinomial models returned them too, with standard errors in the hundreds.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy.optimize import linprog, minimize
from scipy.special import logsumexp

from test_v192_engine_versions import _rerun
from workbench.artifacts import read_json
from workbench.checks.fit_checks import binary_rows, nominal_rows, ordered_rows, separating_columns
from workbench.column_types import LOSSY
from workbench.orchestrator import run_workflow
from workbench.projects import create_project

MODELS = [("logit", "y", {}), ("probit", "y", {}), ("glm:binomial", "y", {}), ("ordinal_logit", "k", {}),
          ("ordinal_logit", "k", {"link": "probit"}), ("multinomial_logit", "m", {})]
IDS = ["logit", "probit", "glm", "ordered-logit", "ordered-probit", "multinomial"]


def _table(tmp_path: Path, *, separated: bool) -> Path:
    rng = np.random.default_rng(3)
    n = 240
    x, c = rng.normal(size=n), (rng.random(n) < 0.15).astype(int)
    latent = 0.6 * x + rng.logistic(size=n)
    k = np.digitize(latent, [-0.7, 0.7]) + 1
    if separated:
        k[c == 1] = 3
    path = tmp_path / "t.csv"
    pd.DataFrame({"x": x, "c": c, "y": (k == 3).astype(int), "k": k, "m": np.array(["a", "b", "c"])[k - 1]}).to_csv(path, index=False)
    return path


def _run(tmp_path: Path, source: Path, family: str, outcome: str, options: dict):
    root = create_project(tmp_path, "p").root
    result = run_workflow(root, [source], mode="auto", model_type=family, y=outcome, x=["x", "c"],
                          **({"model_options": options} if options else {}))
    return result["status"], root / "runs" / result["run_id"]


@pytest.mark.parametrize(("family", "outcome", "options"), MODELS, ids=IDS)
def test_separated_data_are_refused_by_name(tmp_path, family, outcome, options) -> None:
    status, run = _run(tmp_path, _table(tmp_path, separated=True), family, outcome, options)
    messages = " ".join(issue["message"] for issue in read_json(run / "errors.json")["issues"])
    assert status == "failed" and "separated by c, so maximum-likelihood estimates do not exist" in messages, messages


@pytest.mark.parametrize(("family", "outcome", "options"), MODELS, ids=IDS)
def test_other_data_give_the_same_bytes_as_under_the_first_rule(tmp_path, monkeypatch, family, outcome, options) -> None:
    source = _table(tmp_path, separated=False)
    status, new = _run(tmp_path, source, family, outcome, options)
    monkeypatch.setattr("workbench.checks.fit_checks.version_in_force", lambda: LOSSY)
    (tmp_path / "old").mkdir()
    old_status, old = _run(tmp_path / "old", source, family, outcome, options)
    assert status == old_status == "completed"
    packets = [path.relative_to(new) for path in (new / "model_results").rglob("*.json") if path.name.endswith("_1.json")]
    assert packets
    for path in packets:
        assert (new / path).read_bytes() == (old / path).read_bytes()


def test_a_saved_fit_to_separated_data_can_still_be_rerun(tmp_path) -> None:
    source = _table(tmp_path, separated=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("workbench.column_types.run_version", lambda _: LOSSY)
        status, old = _run(tmp_path, source, "ordinal_logit", "k", {})
    assert status == "completed"
    sealed = json.loads((old / "run_inputs.json").read_text())
    del sealed["form"]["column_types_version"]
    (old / "run_inputs.json").write_text(json.dumps(sealed))
    again = _rerun(old, {})
    packet = "model_results/ordinal_logit_1.json"
    assert (again / packet).read_bytes() == (old / packet).read_bytes()


def _grows(design: np.ndarray, codes: np.ndarray, levels: int) -> bool:
    """Whether the penalised multinomial estimates keep growing as the penalty goes to zero."""
    at, seen = np.arange(len(design)), np.eye(levels)[codes]

    def objective(flat, penalty):
        eta = design @ np.vstack([np.zeros(design.shape[1]), flat.reshape(levels - 1, -1)]).T
        total = logsumexp(eta, axis=1)
        score = ((np.exp(eta - total[:, None]) - seen)[:, 1:].T @ design).ravel()
        return -(eta[at, codes] - total).sum() + penalty * flat @ flat / 2, score + penalty * flat

    sizes, flat = [], np.zeros((levels - 1) * design.shape[1])
    for penalty in (1e-3, 1e-9):
        flat = minimize(objective, flat, args=(penalty,), jac=True, method="L-BFGS-B",
                        options={"maxiter": 20000, "maxfun": 50000, "ftol": 1e-16, "gtol": 1e-11}).x
        sizes.append(np.abs(flat).max())
    return sizes[1] > sizes[0] + 3


def test_the_check_agrees_with_whether_penalised_estimates_grow_without_end() -> None:
    rng, answers = np.random.default_rng(11), []
    for index in range(120):
        levels, n = int(rng.integers(2, 5)), int(rng.integers(12, 40))
        flag = (rng.random(n) < 0.3) * 1.0
        design = np.column_stack([np.ones(n), rng.integers(-2, 3, n), flag])
        codes = rng.integers(0, levels, n)
        if index % 2:
            codes = np.where(flag == 1, rng.integers(0, levels), codes)
        if len(np.unique(codes)) < levels or np.linalg.matrix_rank(design) < 3:
            continue
        found = separating_columns(nominal_rows, design, codes, levels) is not None
        if levels == 2:
            assert found == (separating_columns(binary_rows, design, codes) is not None)
            assert found == (separating_columns(ordered_rows, design[:, 1:], codes, 2) is not None)
        assert found == _grows(design, codes, levels), index
        answers.append(found)
    assert min(sum(answers), len(answers) - sum(answers)) > 20


@pytest.mark.parametrize("rows_of", [binary_rows, ordered_rows, nominal_rows])
def test_every_regressor_that_diverges_in_some_direction_is_named(rows_of) -> None:
    rng, separated, several = np.random.default_rng(3), 0, 0
    for _ in range(900):
        n, width, levels = int(rng.integers(15, 60)), int(rng.integers(2, 5)), 2 if rows_of is binary_rows else 3
        regressors = rng.integers(-1, 2, (n, width)).astype(float)
        codes = np.where(regressors[:, 0] >= 1, levels - 1, rng.integers(0, levels, n))
        design = regressors if rows_of is ordered_rows else np.column_stack([np.ones(n), regressors])
        if np.linalg.matrix_rank(np.column_stack([np.ones(n), regressors])) <= width or len(np.unique(codes)) < levels:
            continue
        found = separating_columns(rows_of, design, codes, levels)
        rows, _ = rows_of(design, codes, levels)
        first = design.shape[1] - width
        coefficients = rows.shape[1] - (levels - 1 if rows_of is ordered_rows else 0)
        expected = set()
        for at in range(coefficients):
            if (column := at % design.shape[1]) >= first:
                for sign in (1, -1):
                    solved = linprog(sign * (np.arange(rows.shape[1]) == at), A_ub=-rows, b_ub=np.zeros(len(rows)), bounds=(-1, 1))
                    expected |= {column} if solved.fun < -1e-6 else set()
        assert set(found or []) == expected
        separated, several = separated + bool(expected), several + (len(expected) > 1)
    assert separated > 10 and several > 3


def test_collinear_regressors_are_not_called_separating() -> None:
    rng = np.random.default_rng(4)
    flag, x = (rng.random(120) < 0.2) * 1.0, rng.normal(size=120)
    codes = np.where(flag == 1, 1, rng.integers(0, 2, 120))
    design = np.column_stack([np.ones(120), flag, x, 2 * x])
    assert separating_columns(binary_rows, design, rng.integers(0, 2, 120)) is None
    assert 1 in separating_columns(binary_rows, design, codes)


@pytest.mark.parametrize("operation", ["glm.hurdle_poisson", "glm.hurdle_negative_binomial"])
def test_the_zero_part_of_a_hurdle_model_is_checked(operation) -> None:
    from workbench.engine.packs.glm_extensions.runtime import run_glm_extension

    rng = np.random.default_rng(6)
    flag, x = (rng.random(600) < 0.2) * 1.0, rng.normal(size=600)
    count = rng.poisson(np.exp(0.6 + 0.3 * x))
    frame = pd.DataFrame({"x": x, "flag": flag})

    def outcome(response):
        return run_glm_extension(operation, response, frame, predictor_columns=["x", "flag"])["result"]

    assert "separated" not in str(outcome(count))
    refused = outcome(np.where(flag == 1, count + 1, count))
    assert refused["status"] == "rejected" and "separated by flag" in refused["message"]
    without_zeros = outcome(count + 1)
    assert without_zeros["status"] == "rejected" and "both zero and positive" in without_zeros["message"]
    assert "GLM_INVALID_COUNT" in outcome(count - 1)["message"]
    missing = run_glm_extension(operation, count, frame, predictor_columns=["absent"])["result"]
    assert missing["status"] == "rejected" and "GLM_MISSING_PREDICTOR" in missing["message"]


def test_the_automatic_model_choice_is_checked() -> None:
    from workbench.services.workflow_capability_adapters import WorkflowCapabilityAdapterError, _execute_auto_model

    rng = np.random.default_rng(6)
    flag, x = (rng.random(300) < 0.2) * 1.0, rng.normal(size=300)
    frame = pd.DataFrame({"y": (x + rng.logistic(size=300) > 0) * 1, "x": x, "flag": flag})
    request = {"operation_id": "auto", "column_bindings": {"outcome": "y", "features": ["x", "flag"]}}
    assert _execute_auto_model(frame, request).payload["selected_model_type"] == "logit"
    with pytest.raises(WorkflowCapabilityAdapterError, match="separated by flag"):
        _execute_auto_model(frame.assign(y=np.where(flag == 1, 1, frame["y"])), request)


def test_a_survey_weighted_binary_model_is_checked_on_the_rows_with_weight() -> None:
    from workbench.checks.fit_checks import NoFiniteEstimates
    from workbench.survey.adapters import glm_estimator_spec

    rng = np.random.default_rng(6)
    flag, x = (rng.random(300) < 0.15) * 1.0, rng.normal(size=300)
    y = np.where(flag == 1, 1, (x + rng.logistic(size=300) > 0) * 1)
    y[np.flatnonzero(flag)[0]] = 0
    frame, model = pd.DataFrame({"y": y, "x": x, "flag": flag}), glm_estimator_spec(family="logit", glm_family="binomial", y="y", x=["x", "flag"])
    weights = np.ones(300)
    assert np.isfinite(list(model.refit(frame, weights).values())).all()
    weights[np.flatnonzero(flag)[0]] = 0
    with pytest.raises(NoFiniteEstimates, match="separated by flag"):
        model.refit(frame, weights)


@pytest.mark.parametrize("change", [lambda x: x * 1e-9, lambda x: x * 1e9, lambda x: x + 1e6, lambda x: x * 1e-7 + 1e6])
@pytest.mark.parametrize("rows_of", [binary_rows, ordered_rows])
def test_the_answer_does_not_depend_on_units(rows_of, change) -> None:
    rng = np.random.default_rng(5)
    x = rng.normal(size=200)
    apart, mixed = (x > 0.1).astype(int), (x + rng.logistic(size=200) > 0).astype(int)
    design = change(x)[:, None] if rows_of is ordered_rows else np.column_stack([np.ones(200), change(x)])
    assert separating_columns(rows_of, design, apart) == [design.shape[1] - 1]
    assert separating_columns(rows_of, design, mixed) is None


def test_without_a_constant_a_shift_matters() -> None:
    x = np.array([[1.0], [2.0], [3.0], [4.0]])
    codes = np.array([0, 0, 1, 1])
    assert separating_columns(binary_rows, x, codes) is None
    assert separating_columns(binary_rows, np.column_stack([np.ones(4), x]), codes) == [1]


@pytest.mark.parametrize("rows_of", [binary_rows, ordered_rows, nominal_rows])
def test_one_observation_among_many_decides(rows_of) -> None:
    rng = np.random.default_rng(8)
    n = 250_000
    flag = np.zeros(n)
    flagged = [123, 150_002, 200_001]
    flag[flagged] = 1
    codes = rng.integers(0, 2 if rows_of is binary_rows else 3, n)
    design = np.column_stack([np.ones(n), rng.normal(size=n), flag])[:, 1 if rows_of is ordered_rows else 0:]
    top = codes.max()
    codes[flagged] = top
    assert separating_columns(rows_of, design, codes, top + 1) == [design.shape[1] - 1]
    codes[flagged] = [0, 1, top]
    assert separating_columns(rows_of, design, codes, top + 1) is None
