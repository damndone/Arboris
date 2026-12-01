import numpy as np
import pandas as pd
import pytest
from statsmodels.datasets import grunfeld

from workbench.estimation_v2.linear import fit_linear_frame


def grunfeld_panel():
    frame = grunfeld.load_pandas().data
    unit = pd.factorize(frame["firm"])[0]
    return frame.loc[(unit < 5) & (frame.year < 1940) & (unit != frame.year - 1935)]


def test_incomplete_rectangle_matches_explicit_dummy_projection():
    from workbench.estimation_v2.within import project_two_way_frame

    frame = grunfeld_panel()
    columns = ["invest", "value", "capital"]
    result = project_two_way_frame(frame, columns=columns, entity="firm", time="year")
    # Base R qr(model.matrix(~ factor(firm) + factor(year), data=frame))$rank.
    assert (result.n_entities, result.n_periods, result.n_components, result.absorbed_rank) == (5, 5, 1, 9)
    assert all(n > 2 for n in result.sweeps)
    expected = pd.get_dummies(frame[["firm", "year"]].astype(str), dtype=float).to_numpy()
    source = frame[columns].to_numpy()
    oracle = source - expected @ np.linalg.lstsq(expected, source, rcond=None)[0]
    np.testing.assert_allclose(result.within, oracle, atol=1e-10, rtol=0)
    # Independent base R lm(invest ~ value + capital + factor(firm) + factor(year)).
    slopes = fit_linear_frame(result.within, y="invest", regressors=["value", "capital"])
    np.testing.assert_allclose(slopes.coefficients[1:], [.057637094688403369, -.352507337454928016],
                               atol=1e-10, rtol=0)
    repeat = project_two_way_frame(frame, columns=columns, entity="firm", time="year")
    np.testing.assert_array_equal(result.within, repeat.within)
    assert repeat.sweeps == result.sweeps


def test_iteration_limit_rejects_partial_projection():
    from workbench.estimation_v2.within import project_two_way_frame

    with pytest.raises(ArithmeticError, match="converge"):
        project_two_way_frame(grunfeld_panel(), columns=["invest"], entity="firm", time="year", max_sweeps=2)


def test_absorbed_and_missing_rows_preserve_sample_identity():
    from workbench.estimation_v2.within import project_two_way_frame

    frame = pd.DataFrame({"y": [1., 1., 2., 2., 3., 7., np.nan], "g": [1, 1, 2, 2, 3, None, 3],
                          "t": [0, 1, 0, 1, 2, 2, 1], "unused": np.nan}, index=[8] * 7)
    result = project_two_way_frame(frame, columns=["y"], entity="g", time="t")
    np.testing.assert_array_equal(result.row_positions, np.arange(5))
    np.testing.assert_array_equal(result.within["y"], np.zeros(5))
    assert list(result.within.index) == [8] * 5
    with pytest.raises(ValueError, match="rank deficient"):
        fit_linear_frame(result.within.assign(z=np.arange(5.)), y="z", regressors=["y"])


def test_selected_graph_rank_with_duplicate_singleton_and_excluded_bridge():
    from workbench.estimation_v2.within import project_two_way_frame

    # Two duplicate observations in component 1, one singleton in component 2.
    # The last rows would connect the components and add levels if selected.
    frame = pd.DataFrame({"g": [0, 0, 0, 1, 1, 2, 2, 3], "t": [0, 0, 1, 0, 1, 2, 1, 3],
                          "y": [1., 2., 3., 8., 5., 4., np.nan, np.nan]})
    result = project_two_way_frame(frame, columns=["y"], entity="g", time="t")
    np.testing.assert_array_equal(result.row_positions, np.arange(6))
    # Base R qr(model.matrix(~ factor(g) + factor(t), data=na.omit(frame)))$rank = 4.
    assert (result.n_entities, result.n_periods, result.n_components, result.absorbed_rank) == (3, 3, 2, 4)


def test_large_common_level_does_not_relax_convergence():
    from workbench.estimation_v2.within import project_two_way_frame

    frame = grunfeld_panel().copy()
    frame["small"] = np.arange(len(frame), dtype=float) ** 2
    frame["large"] = 1e15 + frame["small"]
    projection = project_two_way_frame(frame, columns=["small", "large"], entity="firm", time="year")
    np.testing.assert_allclose(projection.within["small"], projection.within["large"], rtol=0, atol=1e-10)


@pytest.mark.parametrize("unit_scale", [1., 2.**-65, 2.**65])
def test_two_way_alias_and_identifiable_cycle_at_different_units(unit_scale):
    from workbench.estimation_v2.within import project_two_way_frame

    rows = [(0, 0), (0, 1), (0, 3), (1, 0), (1, 2), (1, 3), (1, 4),
            (2, 1), (2, 2), (2, 4), (3, 0), (3, 3), (3, 4)]
    frame = pd.DataFrame(rows, columns=["g", "t"])
    frame["y"] = np.arange(len(frame)) ** 2 % 13
    frame["x"] = (7 * frame.g + 3 * frame.t) * unit_scale
    # One observed cycle departs from exact additivity by a few binary64 ulps.
    frame["pulse"] = np.zeros(len(frame))
    frame.loc[6, "pulse"] = unit_scale * 2.**-46
    frame["near"] = frame.x + frame.pulse
    output = project_two_way_frame(frame, columns=["x", "y", "near", "pulse"], entity="g", time="t")
    assert output.absorbed_columns == ("x",)
    np.testing.assert_array_equal(output.within.x, np.zeros(len(frame)))
    with pytest.raises(ValueError, match="rank deficient"):
        fit_linear_frame(output.within, y="y", regressors=["x"])
    # M_F (x + pulse) == M_F pulse; compare at the perturbation's own scale.
    impulse = output.within.pulse / (unit_scale * 2.**-46)
    np.testing.assert_allclose(output.within.near / (unit_scale * 2.**-46), impulse, rtol=0, atol=1e-12)
    assert abs(impulse).max() > .25
    fit = fit_linear_frame(output.within, y="y", regressors=["near"])
    # Base R projection of the unit pulse and y gives slope 9 before rescaling.
    assert fit.coefficients[1] * unit_scale * 2.**-46 == pytest.approx(9., abs=1e-12, rel=0)

    frame["near"] = frame.x + frame.pulse * 2.**32
    identifiable = project_two_way_frame(frame, columns=["y", "near"], entity="g", time="t")
    slope = fit_linear_frame(identifiable.within, y="y", regressors=["near"]).coefficients[1]
    assert slope * unit_scale / 2.**14 == pytest.approx(9., abs=1e-10, rel=0)


def test_indeterminate_additive_roundoff_does_not_publish_partial_or_modify_source():
    from workbench.estimation_v2.within import project_two_way_frame

    rows = [(0, 0), (0, 1), (0, 3), (1, 0), (1, 2), (1, 3), (1, 4),
            (2, 1), (2, 2), (2, 4), (3, 0), (3, 3), (3, 4)]
    frame = pd.DataFrame(rows, columns=["g", "t"])
    frame["x"] = frame.g * np.pi + frame.t * np.e
    frame["y"] = np.arange(len(frame)) ** 2 % 13
    before = frame.copy()
    with pytest.raises(ArithmeticError, match="uncertain numerical rank"):
        project_two_way_frame(frame, columns=["y", "x"], entity="g", time="t")
    pd.testing.assert_frame_equal(frame, before)


def test_grunfeld_homoskedastic_slopes_match_dummy_lm():
    from workbench.estimation_v2.within import fit_two_way_homoskedastic_frame

    fit = fit_two_way_homoskedastic_frame(grunfeld_panel(), y="invest", regressors=["value", "capital"],
                                          entity="firm", time="year")
    assert fit.names == ("value", "capital")
    assert fit.residual_df == 9 and fit.absorbed_rank == 9
    np.testing.assert_array_equal(fit.row_positions, np.arange(20))
    np.testing.assert_allclose(fit.coefficients, [.057637094688403369, -.352507337454928016], atol=1e-10, rtol=0)
    np.testing.assert_allclose(fit.covariance, [[.00064450430012396827, .0011040098832277182],
                                                [.0011040098832277182, .0893941442628406885]], atol=1e-10, rtol=0)
    np.testing.assert_allclose(fit.standard_errors, np.sqrt([.00064450430012396827, .0893941442628406885]),
                               atol=1e-10, rtol=0)
    np.testing.assert_allclose(fit.confidence_intervals, [[.00020750891956889533, .11506668045723784],
                                                         [-1.0288663942615983, .32385171935174228]], atol=1e-10, rtol=0)


def test_disconnected_homoskedastic_fit_uses_selected_graph_and_rejects_invalid_inference():
    from workbench.estimation_v2.within import fit_two_way_homoskedastic_frame

    frame = pd.DataFrame({"g": [0, 0, 0, 1, 1, 2, 2, 2], "t": [0, 0, 1, 0, 1, 2, 2, 1],
                          "x": [1., 4., 2., 3., 8., 1., 3., np.nan], "y": [1, 2, 3, 8, 5, 4, 7, 99]})
    fit = fit_two_way_homoskedastic_frame(frame, y="y", regressors=["x"], entity="g", time="t")
    np.testing.assert_array_equal(fit.row_positions, np.arange(7))
    assert fit.residual_df == 2 and fit.absorbed_rank == 4
    np.testing.assert_allclose(fit.coefficients, [-.16981132075471686], atol=1e-10, rtol=0)
    np.testing.assert_allclose(fit.covariance, [[.34171413314346766]], atol=1e-10, rtol=0)
    np.testing.assert_allclose(fit.confidence_intervals, [[-2.6849837628705773, 2.3453611213611438]],
                               atol=1e-10, rtol=0)
    with pytest.raises(ValueError, match="residual degrees of freedom"):
        fit_two_way_homoskedastic_frame(frame.iloc[[0, 1, 2]], y="y", regressors=["x"], entity="g", time="t")
    with pytest.raises(ValueError, match="rank deficient"):
        fit_two_way_homoskedastic_frame(frame.assign(x2=2*frame.x), y="y",
                                        regressors=["x", "x2"], entity="g", time="t")


def test_joint_alias_hidden_by_large_time_effect_cannot_produce_slope_intervals():
    from workbench.estimation_v2.within import fit_two_way_homoskedastic_frame

    rng = np.random.default_rng(0)
    frame = pd.DataFrame({"g": rng.integers(0, 8, 50), "t": rng.integers(0, 8, 50),
                          "x": rng.integers(0, 13, 50), "y": rng.uniform(size=50)})
    # Exact integer identity on these rows: z - x is wholly a time effect.
    frame["z"] = frame.x + 2**30 * frame.t
    with pytest.raises(ValueError, match="rank"):
        fit_two_way_homoskedastic_frame(frame, y="y", regressors=["x", "z"], entity="g", time="t")
