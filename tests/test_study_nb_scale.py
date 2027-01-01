"""A change of origin or unit must not turn a count model into an unreported fit."""
import numpy as np
import pandas as pd
import pytest
from statsmodels.discrete.discrete_model import NegativeBinomial

from workbench.econometrics.count_models import ML_TOLERANCE, fit_negative_binomial


def population(seed=5):
    rng = np.random.default_rng(seed)
    trend = np.tile(np.arange(8), 180)
    treatment = rng.integers(0, 2, len(trend))
    mu = np.exp(1.2 - .25 * treatment + .07 * trend)
    return pd.DataFrame(dict(y=rng.negative_binomial(2, 2/(2+mu)), t=trend, year=trend + 2016,
                             large=trend * 1000 + 80000, treatment=treatment))


@pytest.mark.parametrize("field,scale", [("year", 1), ("large", 1000)])
@pytest.mark.parametrize("dispersion", ["mean", "constant"])
def test_scale_invariance_and_original_score(field, scale, dispersion):
    frame = population()
    _, original = fit_negative_binomial(frame, "y ~ treatment + t", "nb", dispersion=dispersion)
    _, fit = fit_negative_binomial(frame, "y ~ treatment + " + field, "nb", dispersion=dispersion)
    for key in ("params", "bse"):
        actual = getattr(fit, key).to_numpy()[1:] * [1., scale, 1.]
        np.testing.assert_allclose(actual, getattr(original, key).to_numpy()[1:], rtol=1e-6, atol=1e-9)
    np.testing.assert_array_equal(fit.model.exog[:, -1], frame[field])
    np.testing.assert_allclose(fit.predict(), original.predict(), rtol=1e-6)
    assert np.abs(fit.model.score(np.asarray(fit.params))).max() / len(frame) <= ML_TOLERANCE == 1e-8


def test_success_is_not_refit_and_persistent_failure_names_the_variable(monkeypatch):
    attempts = []
    original = NegativeBinomial.fit

    def record(*args, **kwargs):
        result = original(*args, **kwargs)
        attempts.append(result.params.to_numpy().tobytes())
        if len(attempts) > 1:
            result.mle_retvals["converged"] = False
        return result

    monkeypatch.setattr(NegativeBinomial, "fit", record)
    _, fitted = fit_negative_binomial(population(), "y ~ treatment + t", "nb")
    assert attempts == [fitted.params.to_numpy().tobytes()]
    with pytest.raises(ValueError, match="NB_NOT_CONVERGED.*year.*(center|rescale)"):
        fit_negative_binomial(population(), "y ~ treatment + year", "nb")
