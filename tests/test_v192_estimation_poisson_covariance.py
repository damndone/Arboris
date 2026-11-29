"""Fixed base R glm references evaluated on the final fitted means."""
import numpy as np
import pandas as pd
import pytest

from workbench.estimation_v2 import poisson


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
    # R: m <- glm(y~., data=d, family=poisson(), control=glm.control(epsilon=1e-14))
    # X <- model.matrix(m); mu <- fitted(m); S <- X*(model.response(model.frame(m))-mu)
    # B <- solve(crossprod(X*sqrt(mu))); H <- B %*% crossprod(S) %*% B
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
