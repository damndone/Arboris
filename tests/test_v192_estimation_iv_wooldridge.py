from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from linearmodels.iv import IV2SLS

from workbench.estimation_v2.iv import fit_2sls_frame


@pytest.mark.parametrize("targets, r_wald, r_p", [
    (["d1"], 0.9307975296096257, 0.33465577323035167),
    (["d2", "d1"], 9.6833195767539717, 0.0078939409007205575),
])
def test_hc0_joint_exogeneity_matches_reference(targets, r_wald, r_p):
    frame = pd.read_csv(Path(__file__).parent / "fixtures/fast_engine_iv/data.csv").head(64)
    frame.loc[4, "y"] = np.nan
    roles = dict(y="y", exog=["w"], endog=targets, instruments=["z2", "z1", "z3"])
    fit = fit_2sls_frame(frame, **roles, first_stage=True, wooldridge_regression=True)
    ref = IV2SLS.from_formula("y ~ 1 + w + [" + " + ".join(targets) + " ~ z2 + z1 + z3]",
                              frame.dropna()).fit(cov_type="robust").wooldridge_regression
    check = fit.wooldridge_regression
    assert check.reason is None and check.df == ref.df
    assert check.reference_distribution == ref.dist_name
    assert check.statistic == pytest.approx(r_wald, rel=1e-10, abs=0.)
    assert check.pvalue == pytest.approx(r_p, rel=1e-10, abs=0.)
    assert check.statistic == pytest.approx(ref.stat, rel=1e-10, abs=0.)
    assert check.pvalue == pytest.approx(ref.pval, rel=1e-10, abs=0.)
    baseline = fit_2sls_frame(frame, **roles)
    assert baseline.wooldridge_regression is None
    np.testing.assert_array_equal(fit.coefficients, baseline.coefficients)
    assert len(fit.first_stages) == len(targets)


@pytest.mark.parametrize("case, reason", [
    ("exact_stage", "rank_deficient_augmented_design"),
    ("dependent_controls", "rank_deficient_augmented_design"),
    ("exact_outcome", "undefined_residual_variance"),
])
def test_undefined_regression_preserves_point_fit(case, reason):
    rng = np.random.default_rng(45)
    z, w, u, y = rng.normal(size=(4, 57))
    d = 2*z if case == "exact_stage" else z + u
    e = w + u
    if case == "exact_outcome":
        y = 3 + d
    frame = pd.DataFrame(dict(y=y, d=d, e=e, z=z, w=w))
    targets = ["d", "e"] if case == "dependent_controls" else ["d"]
    fit = fit_2sls_frame(frame, y="y", exog=[], endog=targets, instruments=["z", "w"],
                         wooldridge_regression=True)
    assert fit.wooldridge_regression.reason == reason
    assert fit.wooldridge_regression.statistic is fit.wooldridge_regression.pvalue is None
    assert not fit.first_stages
    assert np.isfinite(fit.coefficients).all()


@pytest.mark.parametrize("instruments, reason", [
    (["z"], "insufficient_residual_df"),
    (["z", "w"], "rank_deficient_augmented_design"),
])
def test_small_samples_keep_point_estimates(instruments, reason):
    frame = pd.DataFrame(dict(y=[2., 3., 7.], d=[1., 4., 3.], z=[0., 1., 3.], w=[2., 0., 1.]))
    roles = dict(y="y", exog=[], endog=["d"], instruments=instruments)
    ordinary = fit_2sls_frame(frame, **roles)
    tested = fit_2sls_frame(frame, **roles, wooldridge_regression=True)
    assert tested.wooldridge_regression.reason == reason
    np.testing.assert_array_equal(ordinary.coefficients, tested.coefficients)
