import numpy as np
import pandas as pd
import pytest
from scipy import stats

from test_v192_quantile_optimum import quantile


def detailed(fit):
    result = []
    for row in fit["cross_quantile_comparisons"]:
        detail = fit["fits"][str(row["lower_quantile"])]["comparison_to_next"][row["term"]]
        assert detail["upper_quantile"] == row["upper_quantile"]
        assert set(detail).intersection(row) == {"upper_quantile"}
        result.append({**row, **detail})
    return result


def joint_data():
    n = 201
    x = np.repeat([0, 1], n)
    normal = np.tile(stats.norm.ppf((np.arange(n) + .5) / n), 2)
    return pd.DataFrame({"x": x, "y": 3 + .5*x + (1 + .25*x)*normal})


def test_dependent_quantile_comparisons_use_the_full_covariance(tmp_path):
    fit = quantile(tmp_path, joint_data(), qs=(.25, .5, .51, .75))
    rows = [r for r in detailed(fit) if r["term"] == "x"]
    assert len(rows) == 3
    assert rows[1]["difference"] == pytest.approx(.0062360403466463765, abs=1e-12)
    for row in rows:
        left, right = (fit["fits"][str(row[which])]["coefficients"]["x"]["std_error"]
                       for which in ("lower_quantile", "upper_quantile"))
        assert 0 < row["std_error"] < np.hypot(left, right)
        assert row["covariance"] > 0
        assert row["std_error"]**2 == pytest.approx(left**2 + right**2 - 2*row["covariance"], abs=1e-13)
        assert row["p_value"] == pytest.approx(2*stats.norm.sf(abs(row["difference"]/row["std_error"])), abs=1e-12)


def test_an_unsupported_difference_has_no_invented_precision(tmp_path):
    data = joint_data()
    fit = quantile(tmp_path, data.assign(y=1 + 2*data.x), qs=(.25, .75))
    for row in detailed(fit):
        assert row["std_error"] is None and row["p_value"] is None
        assert row["inference_unavailable_reason"]


def multivariate():
    rng = np.random.default_rng(711)
    x, z, noise = rng.standard_normal((3, 377))
    return pd.DataFrame({"x": x, "z": z, "y": 2 + .8*x - 2*z + noise*(1 + .3*np.abs(z))})


def test_same_people_enter_both_sides_of_each_resampled_difference(tmp_path):
    from test_v192_quantile_optimum import quantile

    data = multivariate()
    result = quantile(tmp_path, data, ("x", "z"), (.25, .75), 8)
    estimates = []
    random = np.random.default_rng(0)
    for r in range(8):
        indices = random.integers(0, len(data), len(data))
        fit = quantile(tmp_path / str(r), data.iloc[indices], ("x", "z"), (.25, .75))
        estimates.append([row["difference"] for row in fit["cross_quantile_comparisons"]])
    for col, row in enumerate(detailed(result)):
        diff = np.array(estimates)[:, col]
        np.testing.assert_allclose(row["bootstrap_interval"], np.percentile(diff, [2.5, 97.5]), atol=1e-12, rtol=0)
        assert row["bootstrap_std_error"] == pytest.approx(diff.std(ddof=1), abs=1e-12)


@pytest.mark.parametrize("scale", [1., 2.**-40, -(2.**20)])
def test_joint_gaussian_density_sandwich_agrees_with_r_and_stata(tmp_path, scale):
    data = multivariate()
    model = quantile(tmp_path, data.assign(x=scale*data.x), ("x", "z"), (.25, .5, .51, .75))
    terms = detailed(model)
    assert [item["term"] for item in terms] == ["const", "x", "z"] * 3
    actual = []
    for row in terms:
        unit = scale if row["term"] == "x" else 1
        actual.append([row["covariance"]*unit**2, row["std_error"]*abs(unit), row["p_value"]])
    expected = [
        [.0041392458754738503, .078634161850338169, 1.3074472457781455e-24],
        [.0045852508751865056, .08232823538280036, .41791201579610682],
        [.0053593842750938999, .089216268439636398, .087779736430287664],
        [.0068051170160237104, .016639810016890588, .0089539271953035342],
        [.0085239124104607485, .018622784680449481, .11686131127405522],
        [.0096383029034511208, .019928560839078371, .25674330985192273],
        [.0040301682208978562, .075565144655754729, 5.610981701534485e-24],
        [.0041148533982555639, .078774704535245155, .43402780796580487],
        [.0050512075822192037, .085708611391013254, .58355903773500462],
    ]
    np.testing.assert_allclose(actual, expected, rtol=1e-11, atol=0)
    assert set(model["fits"]) == {"0.25", "0.5", "0.51", "0.75"}
