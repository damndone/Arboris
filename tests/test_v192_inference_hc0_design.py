"""HC0 score factorization consumes the fitted design in parameter-major order."""
import numpy as np
import pytest

from workbench.inference import hc0_covariance_from_design, sandwich_covariance


def test_row_order_and_contraction_match_dense_hc0_bits():
    rng = np.random.default_rng(1247)
    design = rng.normal(size=(5, 37))
    residual = rng.normal(size=37)
    inverse_bread = rng.normal(size=(5, 5))
    expected = sandwich_covariance(design.T * residual[:, None], inverse_bread, "HC0")
    actual = hc0_covariance_from_design(design, residual, inverse_bread)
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
