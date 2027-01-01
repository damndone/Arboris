"""Independent OLS sandwich reference, with a deterministic unbalanced cluster design."""
import json
from pathlib import Path

import mpmath as mp
import pytest
import numpy as np

from workbench.inference import hc0_covariance_from_design, sandwich_covariance


REFERENCE = Path(__file__).parents[1] / "docs/superpowers/evaluations/2026-11-21-v1.9.2-inference-validation-ols.json"


@pytest.mark.parametrize("method", ["HC0", "HC1", "HC2", "HC3", "CR1S", "CR2", "CR3", "HAC2"])
def test_external_covariance(method):
    with mp.workdps(60):
        covariance, df = reference(method)
        sources = json.loads(REFERENCE.read_text())
        providers = ["R"]
        if method in {"HC1", "HC2", "HC3", "CR1S"}:
            providers.append("Stata")
        for source in providers:
            for actual, reported in zip(covariance, sources[source][method], strict=True):
                assert abs(actual / mp.mpf(reported) - 1) <= mp.mpf("1e-12")
        if method == "CR2":
            for actual, reported in zip(df, sources["R"]["Satterthwaite"], strict=True):
                assert abs(actual / mp.mpf(reported) - 1) <= mp.mpf("1e-12")


def reference(method):
    """Dense projection algebra is intentional for this 17-row high-precision oracle."""
    design = mp.matrix([[1, 7 * i % 13 - 6] for i in range(1, 18)])
    response = mp.matrix([(3 * i * i + 2 * i) % 19 - 8 for i in range(1, 18)])
    bread = (design.T * design) ** -1
    residual_projection = mp.eye(17) - design * bread * design.T
    residual = residual_projection * response
    scores = mp.diag(residual) * design
    dfs = []
    if method.startswith("HC"):
        power = {"HC0": 0, "HC1": 0, "HC2": 1, "HC3": 2}[method]
        meat = scores.T * mp.diag([residual_projection[i, i] ** -power for i in range(17)]) * scores
        if method == "HC1":
            meat *= mp.mpf(17) / 15
    elif method == "HAC2":
        weights = mp.matrix(17)
        for i in range(17):
            for j in range(17):
                weights[i, j] = max(0, 1 - mp.mpf(abs(i - j)) / 3)
        meat = scores.T * weights * scores
    else:
        meat = mp.zeros(2)
        influence = [mp.zeros(17, 5), mp.zeros(17, 5)]
        for g, (lo, hi) in enumerate([(0, 2), (2, 6), (6, 9), (9, 14), (14, 17)]):
            adjustment = mp.eye(hi - lo)
            if method == "CR2":
                adjustment = mp.sqrtm(residual_projection[lo:hi, lo:hi]) ** -1
            elif method == "CR3":
                adjustment = residual_projection[lo:hi, lo:hi] ** -1
            group_design = design[lo:hi, :].T * adjustment
            score = group_design * residual[lo:hi, :]
            meat += score * score.T
            if method == "CR2":
                loadings = residual_projection[:, lo:hi] * group_design.T * bread
                for j in range(2):
                    influence[j][:, g] = loadings[:, j]
        if method == "CR1S":
            meat *= mp.mpf(5) / 4 * 16 / 15
        if method == "CR2":
            for p in influence:
                gram = p.T * p
                dfs.append(sum(gram[g, g] for g in range(5)) ** 2 / sum(v * v for v in gram))
    return bread * meat * bread.T, dfs


@pytest.mark.parametrize("method", ["HC0", "HC1"])
def test_row_order_and_contraction_match_dense_bits(method):
    from workbench.inference import hc_covariance_from_design

    rng = np.random.default_rng(1247)
    design = rng.normal(size=(5, 37))
    residual = rng.normal(size=37)
    inverse_bread = rng.normal(size=(5, 5))
    expected = sandwich_covariance(design.T * residual[:, None], inverse_bread, method)
    actual = hc_covariance_from_design(design, residual, inverse_bread, method)
    if method == "HC0":
        assert actual.tobytes() == hc0_covariance_from_design(design, residual, inverse_bread).tobytes()
    np.testing.assert_array_equal(actual.view(np.uint64), expected.view(np.uint64))


@pytest.mark.parametrize("field", [0, 1, 2])
@pytest.mark.parametrize("bad", [np.nan, np.inf])
def test_nonfinite_fit_is_refused(field, bad):
    args = [np.ones((2, 7)), np.ones(7), np.eye(2)]
    args[field].flat[-1] = bad
    with pytest.raises(ValueError, match="nonfinite"):
        hc0_covariance_from_design(*args)


@pytest.mark.parametrize("design", [np.ones((7, 2)).T, np.ones((2, 7), dtype=np.float32)])
def test_layout_requiring_design_copy_is_refused(design):
    with pytest.raises(ValueError, match="design"):
        hc0_covariance_from_design(design, np.ones(7), np.eye(2))


def test_design_only_covariance_cannot_skip_leverage_validation():
    from workbench.inference import hc_covariance_from_design

    with pytest.raises(ValueError, match="HC0 or HC1"):
        hc_covariance_from_design(np.ones((2, 7)), np.ones(7), np.eye(2), "HC3")
