import numpy as np
import pandas as pd
import pytest

from test_v192_term_names import _run
from workbench.engine.packs.v186_model_families.runtime import fit_quantile


def sample():
    i = np.arange(105)
    x = i % 21 - 10
    return pd.DataFrame(dict(x=x, y=3 + 2*x + (i // 21 - 2)))


def quantile(path, data, x=("x",), qs=(.5,), reps=0):
    return _run(path, fit_quantile, data, "y", list(x), quantiles=list(qs), bootstrap_reps=reps)


@pytest.mark.parametrize("x0,y0", [(10**4, 0), (10**8, 0), (2**55, 0), (-2**54, 2**54),
                                   (0, 10**12), (0, 2**55)])
def test_translated_quantile_reaches_the_same_check_loss_and_slope(tmp_path, x0, y0):
    data = sample()
    model = quantile(tmp_path, data.assign(x=data.x+x0, y=data.y+y0))
    slope = model["coefficients"]["x"]["estimate"]
    assert slope == pytest.approx(2, abs=1e-12)
    assert model["coefficients"]["const"]["estimate"] == float(3 + y0 - 2*x0)
    assert model["fits"]["0.5"]["loss"] == pytest.approx(63, abs=1e-10)
    assert model["fit_policy_version"] == 7


@pytest.mark.parametrize("multiplier", [0, 2, -(2**40)])
def test_a_second_coefficient_cannot_be_identified_on_the_complete_rows(tmp_path, multiplier):
    data = sample()
    data["z"] = multiplier * data.x + 4
    data.loc[0, ["y", "z"]] = [np.nan, -900]
    with pytest.raises(ValueError, match="(?i)(collinear|constant).*z") as caught:
        quantile(tmp_path, data, ("x", "z"))
    if multiplier:
        assert "x" in str(caught.value)


def test_a_bad_bootstrap_draw_cannot_be_used_as_an_identified_pair(tmp_path):
    data = sample()
    data["rare"] = (data.index == 0).astype(int)
    with pytest.raises(ValueError, match="(?i)(bootstrap|resample).*rare"):
        quantile(tmp_path, data, ("x", "rare"), (.25, .5), 10)


def test_perfect_fit_has_no_density_based_inference(tmp_path):
    data = sample()
    model = quantile(tmp_path, data.assign(y=3 + data.x*2))
    slope = model["coefficients"]["x"]
    assert slope["estimate"] == pytest.approx(2, abs=1e-12)
    assert slope["std_error"] is slope["p_value"] is slope["ci_lower"] is slope["ci_upper"] is None
    assert model["fits"]["0.5"]["inference_unavailable_reason"]


def test_an_outcome_named_like_the_intercept_has_its_own_origin(tmp_path):
    data = sample().rename(columns={"y": "const"})
    data["const"] += 10**11
    data.loc[0, "const"] -= 16
    fit = _run(tmp_path, fit_quantile, data, "const", ["x"], quantiles=[.5])
    assert fit["coefficients"]["const"]["estimate"] == 10**11 + 3
    assert fit["coefficients"]["x"]["estimate"] == 2


def test_no_point_estimate_is_published_without_a_dual_certificate(tmp_path, monkeypatch):
    from scipy import optimize

    solve = optimize.linprog

    def wrong_score(*args, **kwargs):
        result = solve(*args, **kwargs)
        result.x[:] = 0
        return result

    monkeypatch.setattr(optimize, "linprog", wrong_score)
    with pytest.raises(ValueError, match="(?i)optimum.*x"):
        quantile(tmp_path, sample())


def test_the_packet_and_postestimation_use_the_same_reference_quantile(tmp_path):
    import json
    from consistency_cases import analysis

    rng = np.random.default_rng(341)
    data = sample()
    data = data.assign(y=data.y + rng.normal(size=len(data)), x=data.x+2**54)
    run, model = analysis(tmp_path, data, "quantile_regression", model_options={"quantiles": [.3, .45, .8]})
    assert model["reference_quantile"] == .45
    kernel = json.loads((run / "model_results/inference_kernels/quantile_regression_1.json").read_bytes())
    diagnostics = json.loads((run / "model_results/diagnostics_quantile_regression_1.json").read_bytes())
    assert diagnostics["status"] == "family_owned"
    assert kernel["reference_distribution"] == "z"
    for i, term in enumerate(kernel["param_names"]):
        point = model["coefficients"][term]
        assert point == model["fits"]["0.45"]["coefficients"][term]
        assert kernel["params"][i] == point["estimate"]
        assert kernel["vcov"][i][i] == pytest.approx(point["std_error"]**2, rel=1e-13)


def test_one_resample_is_not_an_uncertainty_interval(tmp_path):
    with pytest.raises(ValueError, match="(?i)bootstrap.*(two|2)"):
        quantile(tmp_path, sample(), reps=1)


@pytest.mark.parametrize("q", [.00001, .99999])
def test_a_quantile_with_less_than_one_observation_in_a_tail_cannot_support_a_density_test(tmp_path, q):
    fit = quantile(tmp_path, sample(), qs=(q,))
    assert fit["fits"][str(q)]["inference_unavailable_reason"]
    assert fit["coefficients"]["x"]["p_value"] is None


def test_an_interval_narrower_than_one_unit_of_representation_is_not_printed_as_exact(tmp_path):
    data = sample()
    model = quantile(tmp_path, data.assign(y=data.y+2**55))
    row = model["coefficients"]["const"]
    assert row["std_error"] > 0 and row["ci_lower"] is row["ci_upper"] is None
    assert "rebase" in row["interval_unavailable_reason"].lower()
    assert model["confidence_intervals"]["0.5"]["const"] == [None, None]


@pytest.mark.parametrize("x0,y0", [(2**53,0), (0,2**55), (-(2**55),2**54), (10**10, -10**7)])
def test_reopen_every_quantile_and_reproduce_loss_even_when_a_large_intercept_rounds(tmp_path, x0, y0):
    from consistency_cases import analysis

    original = sample()
    data = original.assign(x=original.x+x0, y=original.y+y0)
    data.loc[0,"y"] -= 5
    _, model = analysis(tmp_path, data, "quantile_regression", model_options={"quantiles":[.25,.5,.75]})
    origins = {k:int(v) for k,v in model["linear_origins"].items()}
    for key, fit in model["fits"].items():
        rows = fit["coefficients"]
        fitted = rows["const"]["centered_intercept"] + (data.x-origins.get("x",0))*rows["x"]["estimate"]
        residual = (data.y-origins.get("y",0)) - fitted
        loss = float(residual @ np.where(residual >= 0, float(key), float(key)-1))
        assert loss == pytest.approx(fit["loss"], abs=1e-12)
