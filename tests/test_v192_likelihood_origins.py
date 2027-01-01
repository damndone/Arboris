import numpy as np
import pandas as pd
import pytest

from consistency_cases import analysis
from test_v192_survival_entry import records
from test_v192_term_names import _run
from workbench.engine.packs.v186_model_families.runtime import fit_multinomial


def nominal():
    i = np.arange(300)
    x = i % 5 - 2
    return pd.DataFrame(dict(x=x, y=np.where(i // 5 < 20 - 7*x, "A",
                                              np.where(i // 5 < 40 - 6*x, "B", "C"))))


def fit_choice(path, data, *terms):
    return _run(path, fit_multinomial, data, "y", list(terms or ("x",)), base_category="A")


@pytest.mark.parametrize("shift,scale", [(0, 1), (10**6, 1), (10**12, 1), (2**55, 1),
                                         (-(2**55), 1), (0, 1e-8), (2**52, 2**24)])
def test_predictions_likelihood_and_score_do_not_depend_on_the_coordinate_system(tmp_path, shift, scale):
    base = nominal()
    data = base.assign(x=shift + scale * base.x)
    result = fit_choice(tmp_path, data)
    rows = result["coefficients"]
    np.testing.assert_allclose([rows["B:x"]["estimate"]*scale, rows["C:x"]["estimate"]*scale,
                                rows["C:x"]["std_error"]*scale],
                               [.44579739980493871, .7239110555813032, .11732642804496196], rtol=0, atol=1e-12)
    pred = np.column_stack([result["predicted_probabilities"][k] for k in "ABC"])
    observed = pd.get_dummies(base.y).to_numpy(dtype=float)
    assert np.log(pred[observed > 0]).sum() == pytest.approx(-306.92703538409211, abs=1e-10)
    residual = observed - pred
    assert np.max(abs(np.column_stack([np.ones(len(base)), base.x]).T @ residual)) < 1e-9
    for level, intercept in [("B", .138723766949), ("C", .04000257858994)]:
        assert rows[level + ":const"]["estimate"] == pytest.approx(
            intercept - shift * rows[level+":x"]["estimate"], rel=1e-13, abs=1e-11)
    assert result["fit_policy_version"] == 7


@pytest.mark.parametrize("offset", [10**8, 10**12, 2**53, -(2**56)])
def test_cox_baseline_absorbs_an_additive_origin_without_changing_slopes_or_information(tmp_path, offset):
    data = records().drop(columns="entry")
    data["x"] = np.round(3 * data.x).astype(int) + offset
    _, model = analysis(tmp_path, data, "survival_cox", y="duration",
                        model_options=dict(event_column="event", group_column="group", ties="efron"))
    row = model["coefficients"]["x"]
    np.testing.assert_allclose([row["estimate"], row["std_error"], row["p_value"]],
                               [.0086899313127156066, .07960189125856218, .91306971867205011], rtol=0, atol=1e-12)


@pytest.mark.parametrize("multiplier", [0, -2, 1e-8])
def test_multinomial_aliases_never_receive_coefficient_tables(tmp_path, multiplier):
    data = nominal()
    with pytest.raises(ValueError, match="(?i)(collinear|constant).*z"):
        fit_choice(tmp_path, data.assign(z=multiplier * data.x if multiplier else 5), "x", "z")


def test_a_convergence_flag_cannot_be_replaced_by_a_finite_return_value(tmp_path, monkeypatch):
    from statsmodels.discrete.discrete_model import MNLogit

    fit = MNLogit.fit

    def flagged(model, *args, **kwargs):
        result = fit(model, *args, **kwargs)
        result.mle_retvals["converged"] = False
        return result

    monkeypatch.setattr(MNLogit, "fit", flagged)
    with pytest.raises(ValueError, match="(?i)(converg|optimum).*x"):
        fit_choice(tmp_path, nominal())


def test_shifted_model_keeps_the_same_likelihood_and_transforms_cross_category_covariances(tmp_path):
    import json
    from workbench.contracts.model.v186_model_families import MultinomialResultContract

    def fit(origin):
        folder = tmp_path / str(origin)
        folder.mkdir()
        data = nominal()
        run, row = analysis(folder, data.assign(x=data.x+origin), "multinomial_logit",
                            model_options=dict(base_category="A"))
        assert MultinomialResultContract.from_dict(row).to_dict() == row
        kernel = json.loads((run / "model_results/inference_kernels/multinomial_logit_1.json").read_bytes())
        assert kernel["param_names"] == ["B:const", "B:x", "C:const", "C:x"]
        assert kernel["loglik"] == pytest.approx(-306.92703538409211, abs=1e-10)
        for i, name in enumerate(kernel["param_names"]):
            assert kernel["params"][i] == row["coefficients"][name]["estimate"]
        return row, np.array(kernel["vcov"])

    base, cov = fit(0)
    moved, public = fit(2**55)
    transform = np.kron(np.eye(2), [[1, -(2.**55)], [0, 1]])
    np.testing.assert_allclose(public, transform @ cov @ transform.T, rtol=1e-13, atol=1e-13)
    for key in ("predicted_probabilities", "marginal_effects"):
        assert base[key] == moved[key]


@pytest.mark.parametrize("name", ["x", "y"])
def test_only_finite_complete_samples_support_results(tmp_path, name):
    data = nominal()
    data[name] = np.nan
    with pytest.raises(ValueError, match="(?i)0 complete rows.*(x|y)"):
        fit_choice(tmp_path, data)


def test_final_scaled_score_is_checked_even_after_the_solver_reports_success(tmp_path, monkeypatch):
    from statsmodels.discrete.discrete_model import MNLogit

    fit = MNLogit.fit

    def displaced(model, *args, **kwargs):
        result = fit(model, *args, **kwargs)
        result._results.params[:] += .1
        return result

    monkeypatch.setattr(MNLogit, "fit", displaced)
    data = nominal()
    with pytest.raises(ValueError, match="(?i)optimum.*x"):
        fit_choice(tmp_path, data.assign(x=data.x*1e-8))


@pytest.mark.parametrize("shift", [2**55, -(2**55), 10**12])
def test_reopened_parameters_reconstruct_the_probabilities_for_an_exact_rebased_row(tmp_path, shift):
    base = nominal()
    data = base.assign(x=base.x+shift)
    run, model = analysis(tmp_path, data, "multinomial_logit", model_options={"base_category":"A"})
    assert run.is_dir()
    x = (data.x - int(model["linear_origins"]["x"])).to_numpy()
    columns = [np.zeros(len(data))]
    for level in ("B","C"):
        intercept = model["coefficients"][level+":const"]
        columns.append(intercept["centered_intercept"] + x*model["coefficients"][level+":x"]["estimate"])
    shares = np.exp(np.column_stack(columns))
    shares /= shares.sum(axis=1, keepdims=True)
    saved = np.column_stack([model["predicted_probabilities"][level] for level in ("A","B","C")])
    np.testing.assert_allclose(shares, saved, rtol=0, atol=1e-14)
