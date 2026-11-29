"""The unit of a Poisson ratio and its two confidence bounds agrees."""
import math
from types import SimpleNamespace

import numpy as np
import pytest

from workbench.econometrics.normalize import normalize_statsmodels_result


@pytest.mark.parametrize("slope,old_increment", [(0.009253515, 100), (-0.00009, 1000), (0.000008, 10000)])
def test_unit_irr_keeps_point_and_interval_per_unit_and_preserves_default(slope, old_increment):
    lower, upper = sorted((slope * 0.5, slope * 1.5))
    fitted = SimpleNamespace(
        model=SimpleNamespace(exog_names=["age"]), nobs=1000, params=[slope],
        bse=[abs(slope) / 4], pvalues=[0.001], conf_int=lambda: np.array([[lower, upper]]),
    )
    legacy = normalize_statsmodels_result(fitted, "poisson_1")
    per_unit = normalize_statsmodels_result(fitted, "poisson_1", unit_irr=True)
    digits = 4 if old_increment == 100 else 6
    assert legacy["irr"]["age"]["irr"] == round(math.exp(old_increment * slope), digits)
    assert "irr_rescale_hint" in legacy["irr"]["age"]
    expected = dict(irr=round(math.exp(slope), 4), irr_ci_lower=round(math.exp(lower), 4),
                    irr_ci_upper=round(math.exp(upper), 4))
    assert per_unit["irr"]["age"] == expected
    assert {key: per_unit["coefficients"]["age"][key] for key in expected} == expected
    assert legacy == normalize_statsmodels_result(fitted, "poisson_1", unit_irr=False)
