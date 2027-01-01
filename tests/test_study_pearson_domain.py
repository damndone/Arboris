import numpy as np
import pandas as pd
import pytest
from scipy import stats

from workbench.statistical_test_pairs import _pearson
from workbench.stats_v2 import adjust_probabilities


@pytest.mark.parametrize("n", [50, 100, 384, 420, 460])
@pytest.mark.parametrize("slope", [0.0, -1.25, 2.0])
def test_pearson_probability_is_a_valid_input_to_the_native_correction(n, slope):
    x = np.arange(n) - (n - 1) / 2
    frame = pd.DataFrame({"x": x, "y": x**2 + slope * x})
    r, original = stats.pearsonr(frame.x, frame.y)
    result = _pearson(frame, "x", "y")
    p = result["p_value"]
    assert r.hex() == result["statistic"].hex()
    assert 0 <= p <= 1
    if 0 <= original <= 1:
        assert p.hex() == float(original).hex()
    else:
        assert slope == 0 and p == 2 * stats.t.sf(abs(r) * np.sqrt((n - 2) / (1 - r**2)), n - 2)
    adjust_probabilities([p])


@pytest.mark.parametrize("p", [-1.0, np.nextafter(1., 2.), np.nan, np.inf])
def test_invalid_probabilities_are_still_refused(p):
    with pytest.raises(ValueError):
        adjust_probabilities([p])
