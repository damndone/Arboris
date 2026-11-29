"""Ordinary Poisson HC0 reuses the fitted design and response residuals."""
from types import SimpleNamespace

import numpy as np
import pandas as pd

from workbench import inference
from workbench.estimation_v2 import poisson_product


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
