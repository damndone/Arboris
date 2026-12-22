"""Named HC0 first-stage equations share the registered IV complete-case sample."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy.stats import chi2
from statsmodels.api import OLS, add_constant
from linearmodels.iv import IV2SLS

from workbench.estimation_v2.iv import fit_2sls_frame


def test_two_endogenous_full_tables_on_the_joint_sample():
    source = Path(__file__).parent / "fixtures/postestimation/iv_two_endogenous_v1811/data.csv"
    frame = pd.read_csv(source).iloc[:40].copy()
    frame.loc[1, "y"] = np.nan
    frame.loc[3, "xe2"] = np.nan
    roles = dict(y="y", exog=["x1"], endog=["xe1", "xe2"], instruments=["z2", "z1"])
    fit = fit_2sls_frame(frame, **roles, first_stage=True)
    ordinary = fit_2sls_frame(frame, **roles)
    assert not ordinary.first_stages
    np.testing.assert_array_equal(ordinary.coefficients, fit.coefficients)
    sample = frame.dropna()
    np.testing.assert_array_equal(fit.row_positions, sample.index)
    design = add_constant(sample[["x1", "z2", "z1"]])
    for equation, target in zip(fit.first_stages, roles["endog"], strict=True):
        model = OLS(sample[target], design).fit(cov_type="HC0")
        assert equation.dependent == target
        assert equation.names == ("Intercept", "x1", "z2", "z1")
        np.testing.assert_allclose(equation.coefficients, model.params, rtol=1e-10)
        np.testing.assert_allclose(equation.covariance, model.cov_params(), rtol=1e-10)
        np.testing.assert_allclose(equation.standard_errors, model.bse, rtol=1e-10)
        wald = model.wald_test(np.eye(4)[2:], scalar=True, use_f=False)
        assert equation.wald_df == 2
        assert equation.wald_statistic == pytest.approx(wald.statistic, rel=1e-10)
        assert equation.wald_pvalue == pytest.approx(chi2.sf(wald.statistic, 2), rel=1e-10, abs=0.)


def test_exact_first_stage_retains_table_and_marks_wald_unavailable():
    z = np.arange(10, dtype=float)
    frame = pd.DataFrame(dict(y=np.cos(z), d=3 + 2 * z, z=z))
    equation, = fit_2sls_frame(frame, y="y", exog=[], endog=["d"], instruments=["z"],
                               first_stage=True).first_stages
    np.testing.assert_allclose(equation.coefficients, [3, 2], rtol=1e-12)
    assert equation.wald_statistic is equation.wald_pvalue is None
    assert equation.wald_df == 1


def test_saturated_first_stage_cannot_claim_hc0():
    frame = pd.DataFrame(dict(y=[1., 3.], z=[0., 1.], d=[2., 5.]))
    with pytest.raises(ValueError, match="positive residual degrees of freedom"):
        fit_2sls_frame(frame, y="y", endog=["d"], exog=[], instruments=["z"], first_stage=True)


def test_singular_joint_restriction_with_nonzero_first_stage_residuals():
    row = np.arange(16.)
    z1, z2 = (row == 0).astype(float), (row == 1).astype(float)
    frame = pd.DataFrame(dict(y=row, d=2*z1 + 7*z2 + np.sin(row), z1=z1, z2=z2))
    equation, = fit_2sls_frame(frame, y="y", exog=[], endog=["d"], instruments=["z1", "z2"],
                               first_stage=True).first_stages
    assert np.all(equation.standard_errors > 0)
    assert equation.wald_df == 2
    assert equation.wald_statistic is equation.wald_pvalue is None


def test_first_stage_inspection_is_independent_of_second_stage_rank():
    from workbench.estimation_v2.iv import first_stages_frame

    z = np.tile([-1., -1., 1., 1.], 4)
    d = np.tile([-1., 1., -1., 1.], 4)
    frame = pd.DataFrame(dict(y=2*z, z=z, d=d))
    frame.loc[len(frame)] = [np.nan, 423., 7.]
    roles = dict(y="y", exog=[], endog=["d"], instruments=["z"])
    with pytest.raises(ValueError, match="rank deficient"):
        fit_2sls_frame(frame, **roles)
    result = first_stages_frame(frame, **roles)
    stage, = result.first_stages
    np.testing.assert_array_equal(result.row_positions, np.arange(16))
    np.testing.assert_array_equal(result.included, np.ones((16, 1)))
    np.testing.assert_array_equal(result.outcome, (2*z)[:, None])
    np.testing.assert_array_equal(result.endogenous, d[:, None])
    np.testing.assert_array_equal(result.instruments, z[:, None])
    np.testing.assert_allclose(stage.coefficients, [0, 0], atol=1e-14)
    assert stage.wald_statistic == pytest.approx(0)
    assert stage.wald_pvalue == pytest.approx(1)


def test_standalone_multi_equation_tables_match_joint_fit_with_ordered_design_views():
    from workbench.estimation_v2.iv import first_stages_frame

    source = Path(__file__).parent / "fixtures/postestimation/iv_two_endogenous_v1811/data.csv"
    frame = pd.read_csv(source).iloc[:40].copy()
    frame.loc[2, "xe2"] = np.nan
    roles = dict(y="y", exog=["x1"], endog=["xe2", "xe1"], instruments=["z2", "z1"])
    result = first_stages_frame(frame, **roles)
    joint = fit_2sls_frame(frame, **roles, first_stage=True)
    np.testing.assert_array_equal(result.row_positions, joint.row_positions)
    retained = frame.iloc[result.row_positions]
    np.testing.assert_array_equal(result.included[:, 1:], retained[roles["exog"]])
    np.testing.assert_array_equal(result.endogenous, retained[roles["endog"]])
    np.testing.assert_array_equal(result.instruments, retained[roles["instruments"]])
    for stage, ref in zip(result.first_stages, joint.first_stages, strict=True):
        np.testing.assert_array_equal(stage.coefficients, ref.coefficients)
        np.testing.assert_array_equal(stage.covariance, ref.covariance)
        assert stage.wald_statistic == ref.wald_statistic
        assert stage.wald_pvalue == ref.wald_pvalue


def test_standalone_mixed_exact_and_noisy_equations_preserve_inputs_and_joint_bits():
    from workbench.estimation_v2.iv import first_stages_frame

    rng = np.random.default_rng(734)
    z, w, noise = rng.normal(size=(3, 63))
    frame = pd.DataFrame(dict(y=noise, exact=3 + 2*z, noisy=w + 0.5*noise, z=z, w=w))
    roles = dict(y="y", exog=[], endog=["noisy", "exact"], instruments=["z", "w"])
    original = frame.copy(deep=True)
    joint = fit_2sls_frame(frame, **roles, first_stage=True)
    separate = first_stages_frame(frame, **roles)
    for stage, reference in zip(separate.first_stages, joint.first_stages, strict=True):
        assert stage.coefficients.tobytes() == reference.coefficients.tobytes()
        assert stage.covariance.tobytes() == reference.covariance.tobytes()
        assert stage.wald_statistic == reference.wald_statistic
        assert stage.wald_pvalue == reference.wald_pvalue
    noisy, exact = separate.first_stages
    assert noisy.wald_statistic > 0
    assert exact.wald_statistic is None
    pd.testing.assert_frame_equal(frame, original, check_exact=True)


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
