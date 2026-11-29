"""Finite Poisson slopes when counts occur on only one predictor level."""
import numpy as np
import pandas as pd
import pytest

from workbench.estimation_v2.poisson import fit_poisson_frame


def test_sparse_counts_at_interior_level_match_r_glm():
    data = pd.DataFrame({"x": [-2, -1, 0, 0, 1, 3], "y": [0, 0, 1, 5, 0, 0]})
    # R: coef(glm(y ~ x, data=d, family=poisson(), control=glm.control(epsilon=1e-14)))
    reference = [0.0057234826549125697, -0.0693592921986204841]
    fit = fit_poisson_frame(data, y="y", regressors=["x"])
    np.testing.assert_allclose(fit.coefficients, reference, rtol=0, atol=1e-10)


@pytest.mark.parametrize("x", [[0, 0, 1, 2], [2, 2, 1, 0]])
def test_counts_only_at_boundary_have_no_finite_slope(x):
    data = pd.DataFrame({"x": x, "y": [1, 5, 0, 0]})
    with pytest.raises(ValueError, match="finite maximum"):
        fit_poisson_frame(data, y="y", regressors=["x"])
