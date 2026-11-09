"""Wooldridge's score test of overidentification, as linearmodels computes it, with less memory."""
from __future__ import annotations

from typing import Any

import numpy as np

_NAME = "Wooldridge's score test of overidentification"


def wooldridge_overid(fitted: Any) -> Any:
    """``fitted.wooldridge_overid`` with the same arithmetic and statistic, bit for bit.

    linearmodels ends the test with ``_OLS(ones, test_functions).fit()``, a whole IV model
    whose construction alone held about 330 MiB for 1M rows (data frames, weights, row
    labels, six weighted copies) to produce one R squared (2026-11-09 footprint
    diagnostics: +453 MiB at the peak of the robust IV reference path). Here the same
    statistic comes from the arrays that R squared uses: unit weights, kappa 0, the same
    ``estimate_parameters`` and sums of squares. Anything that model would reject or
    adjust for (missing values, rank deficiency, a constant test function) goes through
    linearmodels itself.
    """
    from linearmodels.iv._utility import annihilate, proj
    from linearmodels.iv.model import IVLIML
    from linearmodels.shared.hypotheses import InvalidTestStatistic, WaldTestStatistic
    from linearmodels.shared.linalg import has_constant

    model = fitted.model
    exog, endog, instruments = model.exog, model.endog, model.instruments
    nobs, nendog = endog.shape
    ninstr = instruments.shape[1]
    if ninstr - nendog == 0:
        return InvalidTestStatistic("Test requires more instruments than endogenous variables.", name=_NAME)
    endog_hat = proj(endog.ndarray, np.c_[exog.ndarray, instruments.ndarray])
    q = instruments.ndarray[:, : (ninstr - nendog)]
    q_res = annihilate(q, np.c_[exog.ndarray, endog_hat])
    test_functions = q_res * fitted.resids.to_numpy()[:, None]
    if (not np.isfinite(test_functions).all()
            or np.linalg.matrix_rank(test_functions) < test_functions.shape[1]
            or has_constant(test_functions)[0]):
        return fitted.wooldridge_overid
    weights = np.ones((nobs, 1))
    weights = weights / np.nanmean(weights)
    w = np.sqrt(weights)
    wy = np.ones((nobs, 1)) * w
    x = np.c_[test_functions, np.empty((nobs, 0))]
    wx = x * w
    wz = np.c_[test_functions, np.empty((nobs, 0))] * w
    params = IVLIML.estimate_parameters(wx, wy, wz, 0.0)
    weps = wy - wx @ params
    residual_ss = np.squeeze(weps.T @ weps)
    total_ss = float(np.squeeze(wy.T @ wy))
    r2 = float(np.squeeze(1 - residual_ss / total_ss))
    return WaldTestStatistic(nobs * r2, "Model is not overidentified.", ninstr - nendog, name=_NAME)


def prime_wooldridge_overid(fitted: Any) -> None:
    """Fill ``fitted.wooldridge_overid``'s cache so every reader gets the lean computation."""
    if "wooldridge_overid" not in vars(fitted):
        vars(fitted)["wooldridge_overid"] = wooldridge_overid(fitted)
