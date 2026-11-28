"""Poisson log-link point kernel, checked against base R's independent glm."""
import numpy as np
import pandas as pd
import pytest


def test_poisson_named_rows_and_r_coefficients():
    from workbench.estimation_v2.poisson import fit_poisson_frame

    # R 4.6.0: coef(glm(y ~ z + x, family=poisson(), data=d,
    #                control=glm.control(epsilon=1e-14)))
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
