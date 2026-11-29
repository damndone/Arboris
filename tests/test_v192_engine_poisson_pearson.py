"""Pearson summaries retain the diagnostic owner's identity and variance meaning."""
import pytest


@pytest.mark.parametrize("packet", [
    {"model_type": "poisson"}, {"model_type": "glm", "glm_family": "poisson"},
    {"model_type": "poisson_rate"},
])
def test_pearson_facts_follow_the_selected_model(packet):
    from workbench.contracts.model.presentation import poisson_dispersion

    values = {"pearson_chi2": 90.2, "df_resid": 42, "overdispersion_ratio": 2.1476}
    diagnostics = {"chosen": {"model_id": "chosen", "overdispersion": values},
                   "poisson_1": {"model_id": "poisson_1", "overdispersion": {"df_resid": 900}}}
    assert poisson_dispersion("chosen", packet, diagnostics) == values
    diagnostics["chosen"]["model_id"] = "other"
    assert not poisson_dispersion("chosen", packet, diagnostics)
    assert not poisson_dispersion("missing", packet, diagnostics)
    assert not poisson_dispersion("poisson_1", {"model_type": "glm", "glm_family": "binomial"}, diagnostics)


def test_high_pearson_dispersion_describes_the_variance_assumption():
    import numpy as np
    from types import SimpleNamespace
    from workbench.econometrics.diagnostics import compute_diagnostics

    y = np.array([0., 0., 0., 8.] * 10)
    fitted = SimpleNamespace(model=SimpleNamespace(endog=y), predict=lambda: np.full(len(y), 2.),
                             nobs=len(y), df_resid=len(y)-1, params=[np.log(2.)])
    report = compute_diagnostics(fitted, None, "chosen", "poisson")["overdispersion"]
    assert report["df_resid"] == 39 and report["pearson_chi2"] == 240
    assert "model-based standard errors" in report["warning"]
    assert "Poisson model is unreliable" not in report["warning"]
