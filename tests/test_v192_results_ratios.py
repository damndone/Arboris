"""Only the fitted link can justify an odds ratio or a rate ratio."""
import json
import math
from pathlib import Path
import runpy
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.special import ndtr
from statsmodels.genmod import families

from test_v192_fitted_values import FITS, _full_probability, reference_at_saved_estimates
from test_v192_survey_models import MODELS, _packet
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.econometrics.normalize import normalize_statsmodels_result
from workbench.orchestrator import run_workflow
from workbench.orchestrator._report_build import _coefficient_rows
from workbench.projects import create_project


@pytest.fixture(scope="module")
def samples():
    source = Path(__file__).parents[1] / "evaluations/v1.9.2/results/samples.py"
    return dict(runpy.run_path(str(source))["samples"]())


def estimate(case, frame, x, *, outcome=None, identifier="unrelated"):
    function, y, _, options = FITS[case]
    return function(frame, outcome or y, [x], model_id=identifier, **options)[0]


def check_ratio(packet, term, group):
    count = group == "irr"
    value = "irr" if count else "odds_ratio"
    lower, upper = ("irr_ci_lower", "irr_ci_upper") if count else ("ci_lower", "ci_upper")
    coefficient = packet["coefficients"][term]
    ratio = packet[group][term]
    assert ratio["ratio_unit"] == 1
    for key, field in zip([value, lower, upper], ["estimate", "ci_lower", "ci_upper"], strict=True):
        assert ratio[key] == math.exp(coefficient[field]), "Transform all three saved values without rescaling or rounding"
    assert ratio[lower] <= ratio[value] <= ratio[upper]
    assert "irr_rescale_hint" not in ratio
    assert "Intercept" not in packet[group]
    if count:
        assert {k: coefficient[k] for k in ratio} == ratio
    row = next(cell for cell in _coefficient_rows(packet) if cell["term"] == term)
    assert row["ratio_unit"] == 1 and row[value] == ratio[value]
    assert row[lower if count else "odds_ratio_ci_lower"] == ratio[lower]
    assert row[upper if count else "odds_ratio_ci_upper"] == ratio[upper]
    assert row["ci_lower"] == coefficient["ci_lower"] and row["ci_upper"] == coefficient["ci_upper"]


@pytest.mark.parametrize("case", FITS)
def test_link_and_terms_determine_effects_even_with_a_misleading_identifier(samples, case):
    frame = samples["base"]
    function, y, _, options = FITS[case]
    answer, fit = function(frame, y, ["z"], model_id="poisson_workbook", **options)
    with applying_fit_policy({"fit_policy_version": 5}):
        retained = estimate(case, frame, "z", identifier="poisson_workbook")
    _full_probability(answer, retained, fit)
    with applying_fit_policy({"fit_policy_version": 4}):
        old, prior_fit = function(frame, y, ["z"], model_id="poisson_workbook", **options)
    expected = reference_at_saved_estimates(old, prior_fit)
    for name, cell in retained["coefficients"].items():
        assert all(cell[key] == expected["coefficients"][name][key]
                   for key in ("estimate", "std_error", "p_value", "ci_lower", "ci_upper"))
    assert answer["fit_policy_version"] >= 5
    assert answer["fitted_values"] == old["fitted_values"] and answer["residuals"] == old["residuals"]
    if case == "probit":
        assert "odds_ratios" not in answer and "irr" not in answer
    elif case in {"logit", "glm-binary"}:
        assert "irr" not in answer
        check_ratio(answer, "z", "odds_ratios")
    else:
        assert "odds_ratios" not in answer
        check_ratio(answer, "z", "irr")


@pytest.mark.parametrize("term", ["binary", "u"])
def test_probit_exp_is_neither_a_constant_nor_a_correct_binary_odds_ratio(samples, term):
    frame = samples["flags"]
    current = estimate("probit", frame, term)
    with applying_fit_policy({"fit_policy_version": 4}):
        legacy = estimate("probit", frame, term)
    assert "odds_ratios" not in current and "irr" not in current
    intercept, slope = (current["coefficients"][name]["estimate"] for name in ("Intercept", term))
    probabilities = ndtr(intercept + slope * np.arange(3))
    odds = probabilities / (1 - probabilities)
    ratios = odds[1:] / odds[:-1]
    target = [15.1818181818182] if term == "binary" else [3.33977834974819, 3.92733008865196]
    np.testing.assert_allclose(ratios[:len(target)], target, rtol=0, atol=1e-8)
    assert legacy["odds_ratios"][term]["odds_ratio"] == round(math.exp(slope), 4)
    assert abs(math.exp(slope) - ratios[0]) > 1


@pytest.mark.parametrize("case", ["poisson", "rate", "nb2", "glm-poisson"])
@pytest.mark.parametrize("column", ["small", "smaller", "tiny"])
def test_count_ratios_have_one_unit_on_both_sides_of_zero(samples, column, case):
    frame = samples["units_id"]
    result = estimate(case, frame, column)
    check_ratio(result, column, "irr")
    if column == "small":
        reference = {
            "poisson": (1.00254568046972, 1.00222273445935, 1.00286873054291),
            "rate": (1.00254477555484, 1.0022217490784, 1.00286790614607),
            "nb2": (1.00256398884131, 1.00212468072043, 1.00300348954463),
        }
        row = result["irr"][column]
        np.testing.assert_allclose([row[k] for k in ("irr", "irr_ci_lower", "irr_ci_upper")],
                                   reference.get(case, reference["poisson"]), rtol=0, atol=1e-10)
    if case == "poisson":
        negative = estimate(case, frame, column, outcome="rare")
        check_ratio(negative, column, "irr")
        assert negative["irr"][column]["irr"] < 1
        if column == "small":
            assert negative["irr"][column]["irr"] == pytest.approx(.997777125294725, rel=0, abs=1e-13)


def projected(slope, p, family, name="poisson_1"):
    fit = SimpleNamespace(model=SimpleNamespace(exog_names=["const"], family=family), nobs=700,
                          params=[slope], bse=[0.1], pvalues=[p],
                          conf_int=lambda: np.array([[slope-.2, slope+.2]]))
    return normalize_statsmodels_result(fit, name)


@pytest.mark.parametrize("slope", [0.0, -1e-8, 1e-6, .0098])
def test_no_significance_threshold_changes_the_step_and_names_never_declare_a_link(slope):
    records = [projected(slope, p, families.Poisson()) for p in (0., 0.04999, .05, .999)]
    assert all(row["irr"] == records[0]["irr"] for row in records)
    check_ratio(records[0], "const", "irr")
    for link in (None, families.Binomial(link=families.links.Probit()), families.Gaussian(link=families.links.Log())):
        packet = projected(slope, .01, link)
        assert "irr" not in packet and "odds_ratios" not in packet


@pytest.mark.parametrize("slope", [710., -760.])
def test_ratios_outside_representable_range_are_named_instead_of_clipped(slope):
    answer = projected(slope, .5, families.Poisson())
    assert answer["coefficients"]["const"]["estimate"] == slope
    assert "const" not in answer.get("irr", {})
    assert any("const" in warning and "units" in warning for warning in answer["warnings"])


@pytest.mark.parametrize("model", MODELS)
def test_design_inference_uses_the_same_transformation_with_its_own_limits(tmp_path, model):
    _, result = _packet(tmp_path, model, case="full")
    if model == "probit":
        assert "irr" not in result and "odds_ratios" not in result
    else:
        check_ratio(result, "x1", "irr" if model == "poisson" else "odds_ratios")


@pytest.mark.parametrize("covariance", ["unadjusted", "robust"])
def test_new_native_poisson_has_the_exact_unrounded_ratio(samples, tmp_path, covariance):
    path = tmp_path / "units.csv"
    samples["units_id"].to_csv(path, index=False)
    project = create_project(tmp_path, "native").root
    rec = run_workflow(project, [path], mode="auto", model_type="poisson", y="visits", x=["small"],
                       covariance=covariance, estimation_engine="v2")
    assert rec["status"] == "completed"
    result = json.loads((project / "runs" / rec["run_id"] / "model_results/poisson_1.json").read_bytes())
    assert result["estimation_engine_versions"]["numerical_engine_version"] == "v2"
    check_ratio(result, "small", "irr")


@pytest.mark.parametrize("case,field", [("logit", "odds_ratio"), ("glm-binary", "odds_ratio"),
                                        ("poisson", "irr"), ("rate", "irr"), ("nb2", "irr")])
@pytest.mark.parametrize("policy", [5, 6, 7])
def test_explicit_coefficient_workbook_keeps_the_unit_and_distinct_limits(samples, tmp_path, case, field, policy, monkeypatch):
    from workbench.contracts.model import result_versions

    if policy < 7:
        monkeypatch.setattr(result_versions, "CURRENT_FIT_POLICY", policy)
    from contextlib import closing
    from io import BytesIO

    from fastapi.testclient import TestClient
    from openpyxl import load_workbook
    from tests.test_report_export import app

    models = {"rate": "poisson", "glm-binary": "glm:binomial", "nb2": "negative_binomial"}
    path = tmp_path / "observations.csv"
    samples["units_id"].to_csv(path, index=False)
    project = create_project(tmp_path, "workbook").root
    model = models.get(case, case)
    rec = run_workflow(project, [path], mode="auto", model_type=model, y=FITS[case][1],
                       x=["small", "exposure"] if case == "rate" else ["small"])
    assert rec["status"] == "completed"
    response = TestClient(app).post(f"/runs/{rec['run_id']}/report/result-table-export",
                                    params={"project_root": str(project)}, json={"sections": ["coefficients"]})
    assert response.status_code == 200, response.text[:100] if response.status_code != 200 else ""
    with closing(load_workbook(BytesIO(response.content), read_only=True)) as book:
        header, *rows = book["coefficients"].values
        sheet = {cell["term"]: cell for row in rows if (cell := dict(zip(header, row)))}
    cell = sheet["small"]
    assert cell["ratio_unit"] == 1 and cell["fit_policy_version"] == policy
    assert sheet["Intercept"].get(field) is None
    results = project / "runs" / rec["run_id"] / "model_results"
    model = json.loads((results / f"{model.split(':')[0]}_1.json").read_bytes())
    for scale, original in [("", "estimate"), ("_ci_lower", "ci_lower"), ("_ci_upper", "ci_upper")]:
        value = model["coefficients"]["small"][original]
        assert cell[original] == float(format(value, ".16g"))
        assert cell[field + scale] == float(format(math.exp(value), ".16g"))
