"""The estimation engine passes the recorded covariance version to the v2 fitters and refuses any other value."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from workbench.estimation_v2 import FITTER_RESOLVERS, linear, poisson_product

FRAME = pd.DataFrame({"x": np.arange(12.0), "y": [1, 0, 2, 1, 3, 2, 1, 4, 2, 5, 3, 4]})


def context(family, **artifacts):
    predictors = {"ols": "_normalized_x", "poisson": "_poisson_x"}[family]
    return SimpleNamespace(requested_model_type=family, exposure_col=None, data=SimpleNamespace(frame=FRAME),
                           artifacts={"_estimation_engine": "v2", "_covariance": "robust", "_normalized_y": "y",
                                      predictors: ["x"], **artifacts})


def selected_version(family, fit):
    chosen = fit.keywords["native_fit"] if family == "ols" else fit
    return getattr(chosen, "keywords", {}).get("covariance_version", 1)


@pytest.mark.parametrize("family", ["ols", "poisson"])
@pytest.mark.parametrize("artifacts,version", [({}, 1), ({"_covariance_version": 1}, 1), ({"_covariance_version": 2}, 2)])
def test_recorded_version_reaches_the_fitter(family, artifacts, version):
    assert selected_version(family, FITTER_RESOLVERS[family](context(family, **artifacts))) == version


def test_absent_version_keeps_the_released_fitters():
    assert FITTER_RESOLVERS["poisson"](context("poisson")) is poisson_product.fit_poisson
    assert FITTER_RESOLVERS["ols"](context("ols")).keywords["native_fit"] is linear.fit_robust_ols


@pytest.mark.parametrize("family", ["ols", "poisson"])
@pytest.mark.parametrize("version", [None, 0, 3, "2", 2.0, True])
def test_unknown_version_is_refused(family, version):
    with pytest.raises(ValueError, match="covariance version"):
        FITTER_RESOLVERS[family](context(family, _covariance_version=version))


@pytest.mark.parametrize("family", ["ols", "poisson"])
def test_engine_version_one_ignores_the_v2_covariance_version(family):
    assert FITTER_RESOLVERS[family](context(family, _estimation_engine="v1", _covariance_version=2)) is None
