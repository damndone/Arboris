"""Exercise native sum-score conventions with independently fitted family references."""
import json
from pathlib import Path

import numpy as np
import pytest

from workbench.inference import sandwich_covariance


FIXTURE = Path(__file__).parents[1] / "docs/superpowers/evaluations/2026-11-21-v1.9.2-inference-validation-families.json"
REFERENCES = json.loads(FIXTURE.read_text())


def design():
    i = np.arange(1, 40)
    x = np.column_stack((np.ones(len(i)), (7*i) % 13 - 6))
    y = (3*i*i + 2*i) % 19 - 8
    groups = np.repeat(np.arange(6), [3, 8, 7, 9, 5, 7])
    return i, x, y, groups


def compare(name, covariance):
    sources = ["R"] if name == "WLS_HC0" else ["R", "Stata"]
    for source in sources:
        np.testing.assert_allclose(covariance.flatten(), np.array(REFERENCES[source][name], float), rtol=1e-10, atol=0)


@pytest.mark.parametrize("method", ["HC0", "HC1", "HC2", "HC3", "CR1S"])
def test_analytic_weight_score_is_weighted_once(method):
    i, x, y, groups = design()
    w = 1 + i % 4
    weighted_x = np.sqrt(w)[:, None] * x
    q, r = np.linalg.qr(weighted_x)
    beta = np.linalg.solve(r, q.T @ (y * np.sqrt(w)))
    inverse_r = np.linalg.inv(r)
    scores = x * (w * (y - x @ beta))[:, None]
    options = {}
    if method in {"HC2", "HC3"}:
        options["leverage"] = (q*q).sum(axis=1)
    if method == "CR1S":
        options["clusters"] = groups
    cov = sandwich_covariance(scores, inverse_r @ inverse_r.T, method, **options)
    compare(f"WLS_{method}", cov)


def test_iv_uses_projected_design_and_structural_residuals():
    i, exog, u, _ = design()
    z = (5*i) % 17 - 8
    endog = z + exog[:, 1] + u
    y = 2*endog - exog[:, 1] + u
    x = np.column_stack((exog, endog))
    instruments = np.column_stack((exog, z))
    q, _ = np.linalg.qr(instruments)
    projected = q @ (q.T @ x)
    beta = np.linalg.lstsq(projected, y, rcond=None)[0]
    scores = projected * (y - x @ beta)[:, None]
    compare("IV_HC1", sandwich_covariance(scores, np.linalg.inv(projected.T @ x), "HC1"))


def test_poisson_canonical_score_uses_model_information():
    i, x, _, _ = design()
    count = (i*i + 3*i) % 7
    beta = np.zeros(2)
    for _ in range(40):
        mu = np.exp(x @ beta)
        step = np.linalg.solve(x.T @ (mu[:, None] * x), x.T @ (count - mu))
        beta += step
        if np.max(np.abs(step)) < 1e-14:
            break
    else:
        pytest.fail("test reference IRLS did not converge")
    mu = np.exp(x @ beta)
    scores = x * (count - mu)[:, None]
    compare("Poisson_HC0", sandwich_covariance(scores, np.linalg.inv(x.T @ (mu[:, None]*x)), "HC0"))

    from workbench.inference import hc0_covariance_from_design
    bread = np.linalg.inv(x.T @ (mu[:, None] * x))
    actual = hc0_covariance_from_design(np.ascontiguousarray(x.T), count - mu, bread)
    compare("Poisson_HC0", actual)
    dense = sandwich_covariance(scores, bread, "HC0")
    np.testing.assert_array_equal(actual.view(np.uint64), dense.view(np.uint64))


@pytest.mark.parametrize("method", ["HC2", "HC3"])
def test_full_dummy_fe_leverage(method):
    _, x, y, groups = design()
    design_matrix = np.column_stack((x, np.eye(6)[groups, 1:]))
    q, r = np.linalg.qr(design_matrix)
    inverse_r = np.linalg.inv(r)
    scores = design_matrix * (y - q @ (q.T @ y))[:, None]
    covariance = sandwich_covariance(scores, inverse_r @ inverse_r.T, method, leverage=(q*q).sum(axis=1))
    compare(f"DummyFE_{method}", covariance[1:2, 1:2])
