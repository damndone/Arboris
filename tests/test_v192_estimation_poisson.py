"""Poisson log-link point kernel, checked against base R's independent glm.

Fixed base R glm references evaluated on the final fitted means.

Finite Poisson slopes when counts occur on only one predictor level."""
import numpy as np
import pandas as pd
import pytest
from types import SimpleNamespace
from workbench.estimation_v2 import poisson, poisson_product
from workbench import inference
from workbench.estimation_v2.poisson import fit_poisson_frame
import json
import math
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


def test_poisson_named_rows_and_r_coefficients():
    from workbench.estimation_v2.poisson import fit_poisson_frame

    frame = pd.DataFrame({"y": [1, 0, 3, 2, 8, 3, 2, 1, 5, 7],
                          "z": [0, 1, 1, 0, 0, 1, 1, 0, 1, 0],
                          "x": [-3, -2, -1, np.nan, 0, 1, 2, 3, 4, 5]})
    fit = fit_poisson_frame(frame, y="y", regressors=["z", "x"])
    assert fit.names == ("Intercept", "z", "x")
    np.testing.assert_array_equal(fit.row_positions, [0, 1, 2, 4, 5, 6, 7, 8, 9])
    np.testing.assert_allclose(fit.coefficients, [1.20101110830429, -0.39348050425042103, 0.13376289036121988], atol=1e-10, rtol=0)
    assert fit.iterations > 0


@pytest.mark.parametrize("counts", [[0, 0, 0], [1, 0, 0]])
def test_poisson_uncertified_finite_solution(counts):
    from workbench.estimation_v2.poisson import fit_poisson_frame

    with pytest.raises(ValueError, match="finite maximum"):
        fit_poisson_frame(pd.DataFrame({"y": counts, "x": [0, 1, 1]}), y="y", regressors=["x"])


@pytest.mark.parametrize("counts", [[1, -1, 2], [1, 1.5, 2]])
def test_poisson_invalid_count(counts):
    from workbench.estimation_v2.poisson import fit_poisson_frame

    with pytest.raises(ValueError, match="count"):
        fit_poisson_frame(pd.DataFrame({"y": counts}), y="y", regressors=[])


def test_poisson_intercept_only():
    from workbench.estimation_v2.poisson import fit_poisson_frame

    fit = fit_poisson_frame(pd.DataFrame({"y": [0, 1, 8]}), y="y", regressors=[])
    np.testing.assert_allclose(fit.coefficients, [np.log(3)], atol=1e-12, rtol=0)


def test_poisson_existing_r_admission_fixture():
    import json
    from pathlib import Path
    from workbench.estimation_v2.poisson import fit_poisson_frame

    fixture = Path(__file__).parent / "fixtures/admission/glm_poisson"
    oracle = json.loads((fixture / "oracle.json").read_text())
    data = pd.read_csv(fixture / "data.csv")
    fit = fit_poisson_frame(data, y="y", regressors=["x1", "x2"])
    assert fit.residual_df == oracle["inference"]["df_resid"]
    np.testing.assert_allclose(fit.coefficients,
                               [oracle["coefficients"][name] for name in fit.names], atol=1e-10, rtol=0)
    rerun = fit_poisson_frame(data, y="y", regressors=["x1", "x2"])
    assert rerun.coefficients.tobytes() == fit.coefficients.tobytes()
    assert rerun.iterations == fit.iterations


@pytest.mark.parametrize("frame,regressors,model,hc0", [
    (pd.DataFrame({"y": [0, 0, 1, 5, 0, 0] * 10, "x": [-2, -1, 0, 0, 1, 3] * 10}),
     ["x"],
     [[.016666666666666677, 0.], [0., .0071483983092297644]],
     [[.05555215540523107, -.0011317022502931847],
      [-.0011317022502931847, .006840605586010064]]),
    (pd.DataFrame({"y": [1, 0, 3, 2, 8, 3, 2, 1, 5, 7],
                   "z": [0, 1, 1, 0, 0, 1, 1, 0, 1, 0],
                   "x": [-3, -2, -1, np.nan, 0, 1, 2, 3, 4, 5]}),
     ["z", "x"],
     [[.08922020036857252, -.07128289366218499, -.01271065073641985],
      [-.07128289366218499, .14085360498430666, .00520999906897565],
      [-.01271065073641985, .00520999906897565, .00531507685077817]],
     [[.24770602340923520, -.19553297679808127, -.03096817603084213],
      [-.19553297679808127, .20425922752754014, .01840210069506289],
      [-.03096817603084213, .01840210069506289, .00639453545083839]]),
])
def test_poisson_complete_scores_and_covariances(frame, regressors, model, hc0):
    point = poisson.fit_poisson_frame(frame, y="y", regressors=regressors)
    fit = poisson.fit_poisson_inference_frame(frame, y="y", regressors=regressors)
    assert fit.coefficients.tobytes() == point.coefficients.tobytes()
    assert (fit.names, fit.iterations, fit.residual_df) == (point.names, point.iterations, point.residual_df)
    np.testing.assert_array_equal(fit.row_positions, point.row_positions)
    complete = frame.iloc[fit.row_positions]
    x = np.column_stack([np.ones(len(complete)), complete[regressors]])
    np.testing.assert_allclose(fit.scores, x * (complete.y.to_numpy() - np.exp(x @ fit.coefficients))[:, None],
                               atol=1e-12, rtol=0)
    np.testing.assert_allclose(fit.model_covariance(), model, atol=1e-10, rtol=0)
    np.testing.assert_allclose(fit.hc0_covariance(), hc0, atol=1e-10, rtol=0)


def test_saturated_fit_has_model_information_but_no_residual_df_for_hc0():
    frame = pd.DataFrame({"y": [2., 4.], "group": [0., 1.]})
    fit = poisson.fit_poisson_inference_frame(frame, y="y", regressors=["group"])
    np.testing.assert_allclose(fit.model_covariance(), [[.5, -.5], [-.5, .75]], rtol=0, atol=1e-12)
    with pytest.raises(ValueError, match="scores and inverse bread"):
        fit.hc0_covariance()


def test_poisson_inference_refuses_separated_counts():
    frame = pd.DataFrame({"y": [0, 0, 5, 3], "x": [0, 1, 2, 2]})
    with pytest.raises(ValueError, match="finite maximum"):
        poisson.fit_poisson_inference_frame(frame, y="y", regressors=["x"])


def test_robust_fit_uses_one_information_fit_and_shares_residuals(monkeypatch):
    frame = pd.DataFrame({"x": [-2, -1, 0, 0, 1, 3] * 10, "y": [0, 0, 1, 5, 0, 0] * 10})
    ctx = SimpleNamespace(requested_model_type="poisson", exposure_col=None, data=SimpleNamespace(frame=frame),
                          artifacts={"_covariance": "robust", "_normalized_y": "y", "_poisson_x": ["x"]})
    information = []
    sandwiches = []
    fit_arrays = poisson_product._fit_arrays
    hc0 = inference.hc0_covariance_from_design

    def information_fit(y, design, *, bread):
        information.append((design, bread))
        return fit_arrays(y, design, bread=bread)

    def from_design(design, residuals, inverse_bread):
        sandwiches.append((design, residuals, inverse_bread))
        return hc0(design, residuals, inverse_bread)

    def reject_dense_moments(*args):
        raise AssertionError("ordinary robust Poisson requested a dense score matrix")

    monkeypatch.setattr(poisson_product.library(), "arboris_estimation_poisson_moments", reject_dense_moments)
    monkeypatch.setattr(poisson_product, "_fit_arrays", information_fit)
    monkeypatch.setattr(inference, "hc0_covariance_from_design", from_design)
    _, _, fitted = poisson_product.resolve_poisson(ctx)(ctx, SimpleNamespace(checkpoint=lambda: None))

    assert len(information) == len(sandwiches) == 1
    design, residuals, bread = sandwiches[0]
    assert design is information[0][0] and bread is information[0][1]
    assert np.shares_memory(design, fitted.model.exog)
    assert residuals is fitted.resid
    np.testing.assert_array_equal(residuals, fitted.model.endog - fitted.fittedvalues)


def test_multivariable_complete_case_hc0_matches_explicit_score_api_bit_for_bit():
    from workbench.engine.inference_kernels import recorded_inference_kernel
    from workbench.estimation_v2.poisson import fit_poisson_inference_frame

    frame = pd.DataFrame({"y": [1, 0, 3, 2, 8, 3, 2, 1, 5, 7],
                          "z": [0, 1, 1, 0, 0, 1, 1, 0, 1, 0],
                          "x": [-3, -2, -1, np.nan, 0, 1, 2, 3, 4, 5]})
    ctx = SimpleNamespace(requested_model_type="poisson", exposure_col=None, data=SimpleNamespace(frame=frame),
                          artifacts={"_covariance": "robust", "_normalized_y": "y", "_poisson_x": ["z", "x"]})
    reference = fit_poisson_inference_frame(frame, y="y", regressors=["z", "x"])
    model_id, _, fit = poisson_product.resolve_poisson(ctx)(ctx, SimpleNamespace(checkpoint=lambda: None))
    kernel = recorded_inference_kernel(ctx, model_id)
    assert fit.params.tobytes() == reference.coefficients.tobytes()
    assert np.asarray(kernel["vcov"]).tobytes() == reference.hc0_covariance().tobytes()


def test_sparse_counts_at_interior_level_match_r_glm():
    data = pd.DataFrame({"x": [-2, -1, 0, 0, 1, 3], "y": [0, 0, 1, 5, 0, 0]})
    reference = [0.0057234826549125697, -0.0693592921986204841]
    fit = fit_poisson_frame(data, y="y", regressors=["x"])
    np.testing.assert_allclose(fit.coefficients, reference, rtol=0, atol=1e-10)


@pytest.mark.parametrize("x", [[0, 0, 1, 2], [2, 2, 1, 0]])
def test_counts_only_at_boundary_have_no_finite_slope(x):
    data = pd.DataFrame({"x": x, "y": [1, 5, 0, 0]})
    with pytest.raises(ValueError, match="finite maximum"):
        fit_poisson_frame(data, y="y", regressors=["x"])


@pytest.mark.parametrize("covariance", ["unadjusted", "robust"])
@pytest.mark.parametrize("policy", [4, 5])
def test_public_poisson_small_slope_irr_is_per_unit(tmp_path, covariance, monkeypatch, policy):
    from workbench.contracts.model import result_versions

    monkeypatch.setattr(result_versions, "CURRENT_FIT_POLICY", policy)
    source = tmp_path / "counts.csv"
    source.write_text("x,y\n" + "0,0\n0,2\n100,1\n100,3\n" * 25)
    project = create_project(tmp_path, "unit-ratio")
    run = run_workflow(project.root, [source], mode="auto", model_type="poisson",
                       y="y", x=["x"], estimation_engine="v2", covariance=covariance)
    root = project.root / "runs" / run["run_id"]
    assert run["status"] == "completed", (root / "errors.json").read_text()
    model = json.loads((root / "model_results/poisson_1.json").read_bytes())
    coefficient = model["coefficients"]["x"]
    expected = {
        "irr": round(2 ** (1 / 100), 4),
        "irr_ci_lower": round(math.exp(coefficient["ci_lower"]), 4),
        "irr_ci_upper": round(math.exp(coefficient["ci_upper"]), 4),
    }
    if policy >= 5:
        expected = {"irr": math.exp(coefficient["estimate"]), "irr_ci_lower": math.exp(coefficient["ci_lower"]),
                    "irr_ci_upper": math.exp(coefficient["ci_upper"]), "ratio_unit": 1}
    assert model["irr"]["x"] == expected
    assert {key: coefficient[key] for key in expected} == expected
