"""The standard errors of zero-inflated Poisson and hurdle models, against Stata, R and 40-digit arithmetic."""

from __future__ import annotations

import json
import math
from pathlib import Path

import mpmath as mp
import numpy as np
import pandas as pd
import pytest

from workbench.contracts.common.envelope import ContractError
from workbench.contracts.model.glm_extensions import HURDLE_INFERENCE, GLMExtensionRequest, GLMExtensionResultEnvelope
from workbench.engine.packs.glm_extensions import run_glm_extension
from workbench.engine.packs.glm_extensions.runtime import _TruncatedCounts

FIXTURES = Path(__file__).parent / "fixtures" / "count_parts"
DATA = pd.read_csv(FIXTURES / "counts.csv")
STATA = json.loads((FIXTURES / "reference_stata.json").read_text(encoding="utf-8"))
R = json.loads((FIXTURES / "reference_r.json").read_text(encoding="utf-8"))
RESPONSES = {"zero_inflated_poisson": "zip", "zero_inflated_negative_binomial": "zinb",
             "hurdle_poisson": "hurdle_poisson", "hurdle_negative_binomial": "hurdle_negative_binomial"}
COUNT, ZERO = ["x1", "x2", "g"], ["x1", "g"]


def _run(case, frame=DATA, response=None, **options):
    options = {"zero_predictor_columns": ZERO, **options}
    if case.startswith("hurdle"):
        options["positive_predictor_columns"] = COUNT
    return run_glm_extension(f"glm.{case}", frame[response or RESPONSES[case]], frame[COUNT],
                             predictor_columns=COUNT, **options)


def _reported(packet, case):
    parts = packet["result"]["coefficient_estimands"]
    count = parts["positive_count" if case.startswith("hurdle") else "count"]
    terms = {f"count:{name}": item for name, item in count.items()}
    if case.startswith("zero"):
        terms |= {f"zero:{name}": item for name, item in parts["zero"].items()}
    return {name: [item["estimate"], item["standard_error"]] for name, item in terms.items()}


@pytest.mark.parametrize("case,tolerance", [
    ("zero_inflated_poisson", 5e-4), ("hurdle_poisson", 1e-8), ("hurdle_negative_binomial", 1e-7),
])
def test_estimates_and_standard_errors_agree_with_stata(case, tolerance):
    """Statsmodels stops within a few ten-thousandths of a standard error of the zero-inflated maximum."""
    assert STATA[case]["converged"]
    terms = {name: value for name, value in STATA[case]["terms"].items() if name != "lnalpha"}
    reported = _reported(_run(case), case)
    assert reported.keys() == terms.keys()
    for name, (estimate, error) in terms.items():
        assert abs(reported[name][0] - estimate) <= tolerance * error, name
        assert reported[name][1] == pytest.approx(error, rel=tolerance), name


@pytest.mark.parametrize("case,tolerance", [
    ("zero_inflated_poisson", 5e-4), ("hurdle_poisson", 1e-6), ("hurdle_negative_binomial", 1e-6),
])
def test_estimates_and_standard_errors_agree_with_r(case, tolerance):
    order = (["zero:const", "zero:x1", "zero:g"] if case.startswith("zero") else []) + ["count:const", "count:x1", "count:x2", "count:g"]
    reported = _reported(_run(case), case)
    for name, estimate, error in zip(order, R[case]["estimate"], R[case]["standard_error"]):
        assert abs(reported[name][0] - estimate) <= tolerance * error, name
        assert reported[name][1] == pytest.approx(error, rel=tolerance), name


def test_the_dispersion_agrees_with_stata():
    alpha = _run("hurdle_negative_binomial")["result"]["coefficient_estimands"]["dispersion"]["alpha"]["estimate"]
    assert math.log(alpha) == pytest.approx(STATA["hurdle_negative_binomial"]["terms"]["lnalpha"][0], abs=1e-7)


def _exact(counts, design, dispersion):
    def value(*theta):
        total, a = mp.mpf(0), theta[-1]
        for count, row in zip(counts, design):
            mean = mp.exp(mp.fdot([mp.mpf(float(item)) for item in row], theta[:-1]))
            if dispersion == 0:
                total += count * mp.log(mean) - mean - mp.loggamma(count + 1) - mp.log(-mp.expm1(-mean))
                continue
            size, spread = 1 / a, mp.log1p(a * mean)
            total += (mp.loggamma(count + size) - mp.loggamma(size) - mp.loggamma(count + 1) - size * spread
                      + count * (mp.log(a * mean) - spread) - mp.log(-mp.expm1(-size * spread)))
        return total
    return value


@pytest.mark.parametrize("dispersion", [1e-10, 1e-4, 0.049, 0.7, 60.0])
@pytest.mark.parametrize("largest", [6, 5_000, 2_000_000])
def test_the_derivatives_are_exact(dispersion, largest):
    counts = np.array([1.0, 2.0, 5.0, float(largest)])
    design = np.column_stack([np.ones(4), [0.3, -1.2, 0.8, 0.1]])
    coefficients = np.array([math.log(largest / 3.0), 0.4])
    value, gradient, information = _TruncatedCounts(counts, design).at(coefficients, dispersion)
    with mp.workdps(40):
        exact, at = _exact([int(item) for item in counts], design, dispersion), [mp.mpf(float(item)) for item in (*coefficients, dispersion)]
        unit = lambda *axes: tuple(axes.count(axis) for axis in range(3))
        second = np.array([[float(-mp.diff(exact, at, unit(row, column))) for column in range(3)] for row in range(3)])
        first = np.array([float(mp.diff(exact, at, unit(axis))) for axis in range(3)])
        assert value == pytest.approx(float(exact(*at)), rel=1e-12, abs=3e-16 * largest * math.log(largest))
    scale = np.sqrt(np.abs(np.diag(second)))
    np.testing.assert_allclose(gradient / scale, first / scale, atol=1e-8, rtol=1e-10)
    np.testing.assert_allclose(information / np.outer(scale, scale), second / np.outer(scale, scale), atol=1e-8)


@pytest.mark.parametrize("case", ["hurdle_poisson", "hurdle_negative_binomial"])
def test_the_scale_of_a_regressor_does_not_change_the_answer(case):
    scaled = DATA.assign(x1=DATA["x1"] * 1e6, x2=DATA["x2"] / 1e4 + 50.0)
    plain, other = _reported(_run(case), case), _reported(_run(case, scaled), case)
    assert other["count:x1"] == pytest.approx([item / 1e6 for item in plain["count:x1"]], rel=1e-6)
    assert other["count:x2"] == pytest.approx([item * 1e4 for item in plain["count:x2"]], rel=1e-6)
    assert other["count:g"] == pytest.approx(plain["count:g"], rel=1e-6)


def test_the_order_of_the_rows_does_not_change_the_answer():
    shuffled = DATA.sample(frac=1.0, random_state=4)
    for case in ("hurdle_poisson", "hurdle_negative_binomial"):
        plain, other = _reported(_run(case), case), _reported(_run(case, shuffled), case)
        for name, item in plain.items():
            assert other[name] == pytest.approx(item, rel=1e-7), (case, name)


@pytest.mark.parametrize("positive,reason", [
    ([1] * 12, "GLM_SEPARATED"),
    ([2, 3, 2, 3, 3, 2, 3, 2, 2, 3, 3, 2], "GLM_NOT_OVERDISPERSED"),
    ([1, 1, 1, 1, 1, 900, 1, 1, 1, 1, 1, 40000], "GLM_DISPERSION_UNBOUNDED"),
])
def test_counts_without_a_finite_estimate_are_refused_by_name(positive, reason):
    predictor = [0.2, -1.0, 0.7, 1.4, -0.3, 0.1, -0.8, 0.9, 0.0, 1.1, -1.3, 0.4]
    frame = pd.DataFrame({"y": positive + [0] * 12, "x": predictor + predictor[::-1]})
    result = run_glm_extension("glm.hurdle_negative_binomial", frame["y"], frame[["x"]], predictor_columns=["x"])["result"]
    assert result["status"] == "rejected"
    assert result["message"].startswith(reason)


def test_a_regressor_that_separates_the_ones_is_refused_by_name():
    frame = pd.DataFrame({"y": [1, 1, 1, 1, 2, 5, 3, 1, 0, 0, 0, 0], "group": [1.0] * 4 + [0.0] * 4 + [1.0, 1.0, 0.0, 0.0],
                          "x": [0.1, -0.4, 1.2, 0.3, 0.8, 0.5, -0.9, 0.2, 0.6, -0.2, 0.4, -0.7]})
    result = run_glm_extension("glm.hurdle_poisson", frame["y"], frame[["group", "x"]], predictor_columns=["group", "x"])["result"]
    assert result["message"].startswith("GLM_SEPARATED")
    assert "separated by group," in result["message"]


def test_regressors_collinear_among_the_positive_counts_are_refused():
    frame = pd.DataFrame({"y": [1, 3, 2, 4, 2, 1] + [0] * 8,
                          "a": [0.1, 0.5, -0.4, 0.9, 1.1, -0.6, 0.3, 0.2, -0.8, 0.7, 1.3, -0.5, 0.4, 0.0]})
    frame["b"] = frame["a"].where(frame["y"] > 0, 0.5 - frame["a"] ** 3)
    result = run_glm_extension("glm.hurdle_poisson", frame["y"], frame[["a", "b"]], predictor_columns=["a", "b"])["result"]
    assert result["message"].startswith("GLM_SINGULAR_DESIGN")


@pytest.mark.parametrize("case", ["hurdle_poisson", "hurdle_negative_binomial"])
def test_a_result_saved_by_the_first_version_still_opens(case):
    saved = _run(case)
    saved["result"].pop("method_version")
    with pytest.raises(ContractError, match="method of its version"):
        GLMExtensionResultEnvelope.from_dict(saved)
    saved["result"]["inference"] = {"positive_count": dict(HURDLE_INFERENCE[1])}
    assert GLMExtensionResultEnvelope.from_dict(saved).to_dict()["result"]["inference"] == saved["result"]["inference"]


def test_only_changed_methods_carry_a_version():
    versions = {case: _run(case)["result"].get("method_version") for case in RESPONSES}
    assert versions == {"zero_inflated_poisson": 2, "zero_inflated_negative_binomial": None,
                        "hurdle_poisson": 2, "hurdle_negative_binomial": 2}


def test_a_saved_request_with_the_old_solver_still_runs_and_reports_the_one_used():
    fit = _run("hurdle_poisson", optimizer="bfgs")["result"]["fit"]
    assert fit["optimizer"] == "newton" and fit["iterations"] < 20
    with pytest.raises(ContractError, match="optimizer"):
        GLMExtensionRequest.from_dict({**_request("glm.zero_inflated_poisson"), "optimizer": "newton"})


def _request(operation_id):
    from workbench.engine.packs.glm_extensions.runtime import _defaults

    return _defaults(operation_id, COUNT).to_dict()


def test_a_covariance_that_does_not_exist_is_named_not_leaked(monkeypatch):
    from statsmodels.discrete.count_model import ZeroInflatedNegativeBinomialP

    fit = ZeroInflatedNegativeBinomialP.fit

    def without_covariance(self, *args, **kwargs):
        fitted = fit(self, *args, **kwargs)
        fitted._results.normalized_cov_params = None
        return fitted

    monkeypatch.setattr(ZeroInflatedNegativeBinomialP, "fit", without_covariance)
    result = _run("zero_inflated_negative_binomial")["result"]
    assert (result["status"], result["reason_code"]) == ("failed", "GLM_NUMERICAL_FAILURE")
