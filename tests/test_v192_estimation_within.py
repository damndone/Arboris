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


def test_large_common_level_does_not_relax_convergence():
    from workbench.estimation_v2.within import project_two_way_frame

    frame = grunfeld_panel().copy()
    frame["small"] = np.arange(len(frame), dtype=float) ** 2
    frame["large"] = 1e15 + frame["small"]
    projection = project_two_way_frame(frame, columns=["small", "large"], entity="firm", time="year")
    np.testing.assert_allclose(projection.within["small"], projection.within["large"], rtol=0, atol=1e-10)
