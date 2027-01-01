"""A change of coordinates must preserve the fitted likelihood and both sides of an LR test."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from scipy import special, stats

from test_v192_engine_versions import _read, _rerun
from test_v192_ordered_cut_points import FAMILY, FOLDER, KERNEL, PACKET
from workbench.orchestrator import run_workflow
from workbench.postestimation.comparison_data import assert_lr_comparable
from workbench.postestimation.core import PostestimationRefusal
from workbench.postestimation.registry import COMPLETED_RUN_ORACLES, run_operation
from workbench.projects import create_project
from workbench.services.results_service import read_model_results

SUMMARY = ("llf", "llnull", "llr", "llr_pvalue", "aic", "bic", "pseudo_r2")
DATA = pd.read_csv(FOLDER / "ordered.csv", float_precision="round_trip")


def _reference(source):
    rows = (FOLDER / f"likelihood-{source}.txt").read_text().splitlines()
    return {(y, link): np.asarray(values, dtype=float) for y, link, *values in map(str.split, rows)}


REFERENCES = {source: _reference(source) for source in ("r", "stata")}


def _fit(folder, y, link, columns=("x", "z")):
    project = create_project(folder, "p").root
    outcome = run_workflow(project, [FOLDER / "ordered.csv"], mode="auto", model_type=FAMILY,
                           y=y, x=list(columns), model_options={"link": link})
    assert outcome["status"] == "completed", outcome
    return project / "runs" / outcome["run_id"]


@pytest.fixture(scope="module", params=list(REFERENCES["r"]))
def pair(request, tmp_path_factory):
    y, link = request.param
    return (y, link), *(_fit(tmp_path_factory.mktemp("ordered"), y, link, columns)
                        for columns in (("x", "z"), ("x",)))


def _loglik(y, link, columns, params):
    cdf = special.expit if link == "logit" else special.ndtr
    eta = DATA[list(columns)].to_numpy() @ params[:len(columns)]
    edges = np.r_[-np.inf, params[len(columns):], np.inf]
    levels = DATA[y].to_numpy()
    return np.log(cdf(edges[levels] - eta) - cdf(edges[levels - 1] - eta)).sum()


def test_the_reported_cut_points_give_the_saved_likelihood_and_test(pair):
    (y, link), full, reduced = pair
    ll = []
    for run, columns in ((full, ("x", "z")), (reduced, ("x",))):
        kernel, result = _read(run, KERNEL), _read(run, PACKET)
        terms = [*columns, *(f"{i}/{i + 1}" for i in range(1, DATA[y].nunique()))]
        params = np.array([result["coefficients"][name]["estimate"] for name in terms])
        ll.append(_loglik(y, link, columns, params))
        assert kernel["loglik"] == pytest.approx(ll[-1], abs=1e-11), "Save llf before converting log distances to cuts"
        assert result["llf"] == kernel["loglik"]
        assert result["fit_policy_version"] == _read(run, "run_inputs.json")["form"]["fit_policy_version"] >= 2
        assert read_model_results(run)[0]["llf"] == result["llf"]
    test = run_operation("lr", [_read(run, KERNEL) for run in (full, reduced)], {})
    assert test["df"] == 1
    assert test["statistic"] == pytest.approx(2 * (ll[0] - ll[1]), abs=1e-11)
    assert test["p_value"] == pytest.approx(stats.chi2.sf(test["statistic"], 1), rel=1e-13, abs=0)


@pytest.mark.parametrize("source", REFERENCES)
def test_compare_at_the_same_point_as_the_external_solvers(request, pair, source):
    assert request.node.nodeid.split("[")[0] == COMPLETED_RUN_ORACLES[FAMILY, "lr"]
    key, full, reduced = pair
    assert_lr_comparable(full, _read(full, KERNEL), reduced, _read(reduced, KERNEL))
    values = REFERENCES[source][key]
    ref = dict(zip(SUMMARY, values[:len(SUMMARY)], strict=True))
    result = _read(full, PACKET)
    size = len(result["coefficients"])
    optimum = _loglik(*key, ("x", "z"), values[10:10 + size])
    assert optimum == pytest.approx(ref["llf"], abs=1e-10)
    gap = optimum - _loglik(*key, ("x", "z"), np.array(_read(full, KERNEL)["params"]))
    assert -1e-10 <= gap < 1e-7
    assert result["llf"] + gap == pytest.approx(ref["llf"], abs=1e-10)
    assert result["llnull"] == pytest.approx(ref["llnull"], abs=1e-10)
    for key in ("aic", "bic"):
        assert result[key] - 2 * gap == pytest.approx(ref[key], abs=1e-10)
    assert result["llr"] + 2 * gap == pytest.approx(ref["llr"], abs=1e-10)
    assert result["pseudo_r2"] - gap / ref["llnull"] == pytest.approx(ref["pseudo_r2"], abs=1e-13)
    assert result["llr_pvalue"] == pytest.approx(stats.chi2.sf(result["llr"], 2), abs=0, rel=1e-13)
    assert stats.chi2.sf(result["llr"] + 2 * gap, 2) == pytest.approx(ref["llr_pvalue"], abs=0, rel=1e-10)
    test = run_operation("lr", [_read(run, KERNEL) for run in (full, reduced)], {})
    reduced_gap = values[7] - _read(reduced, KERNEL)["loglik"]
    assert -1e-10 <= reduced_gap < 1e-7
    statistic = test["statistic"] + 2 * (gap - reduced_gap)
    assert statistic == pytest.approx(values[8], abs=1e-10)
    assert stats.chi2.sf(statistic, 1) == pytest.approx(values[9], abs=0, rel=1e-10)


def test_the_likelihood_fix_alone_preserves_every_coefficient_and_old_replay(tmp_path_factory, monkeypatch):
    from workbench.contracts.model import result_versions
    with monkeypatch.context() as patch:
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", 1)
        old = _fit(tmp_path_factory.mktemp("old"), "five", "logit")
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", 2)
        fixed = _fit(tmp_path_factory.mktemp("fixed"), "five", "logit")
    saved = {path: (old / path).read_bytes() for path in (PACKET, KERNEL)}
    assert "llf" not in read_model_results(old)[0]
    assert _read(old, KERNEL)["loglik"] != _read(fixed, KERNEL)["loglik"]
    assert _read(old, PACKET)["coefficients"] == _read(fixed, PACKET)["coefficients"]
    assert _read(old, KERNEL)["vcov"] == _read(fixed, KERNEL)["vcov"]
    with pytest.raises(PostestimationRefusal, match="new analyses"):
        run_operation("lr", [_read(run, KERNEL) for run in (fixed, old)], {})
    child = _rerun(old, {})
    for path, data in saved.items():
        assert (old / path).read_bytes() == (child / path).read_bytes() == data


def test_lr_cannot_compare_different_links(tmp_path_factory):
    full = _fit(tmp_path_factory.mktemp("full"), "three", "logit")
    reduced = _fit(tmp_path_factory.mktemp("reduced"), "three", "probit", ("x",))
    with pytest.raises(PostestimationRefusal, match="link"):
        assert_lr_comparable(full, _read(full, KERNEL), reduced, _read(reduced, KERNEL))
    with pytest.raises(PostestimationRefusal, match="link"):
        run_operation("lr", [_read(run, KERNEL) for run in (full, reduced)], {})


def test_registered_lr_binds_the_two_completed_runs(tmp_path):
    from types import SimpleNamespace
    from workbench.agent.postestimation_steps import execute_postestimation_step

    project = create_project(tmp_path, "lr").root
    runs = []
    for columns in (["x", "z"], ["x"]):
        value = run_workflow(project, [FOLDER / "ordered.csv"], mode="auto", model_type=FAMILY,
                             y="three", x=columns, model_options={"link": "probit"})
        assert value["status"] == "completed"
        runs.append(value["run_id"])
    step = SimpleNamespace(operation_id="postestimation.lr", depends_on=(), spec={
        "model_ref": "model:ordinal_logit_1", "restricted_model_ref": "model:ordinal_logit_1",
        "restricted_model_run_id": runs[1],
    })
    result = execute_postestimation_step(project, runs[0], step)[0]
    assert result["restricted_model_run_id"] == runs[1]
    assert result["statistic"] == 2 * (_read(project / "runs" / runs[0], PACKET)["llf"] -
                                       _read(project / "runs" / runs[1], PACKET)["llf"])


def test_invalid_or_partial_likelihood_evidence_is_refused(pair):
    from workbench.contracts.common.envelope import ContractError
    from workbench.contracts.model.v186_model_families import OrdinalResultContract

    _, full, _ = pair
    result = _read(full, PACKET)
    for key, value in (("llf", float("nan")), ("df_model", True), ("fit_policy_version", 99),
                       ("llr_pvalue", 2.0), ("bic", None)):
        with pytest.raises(ContractError):
            OrdinalResultContract.from_dict({**result, key: value})
    with pytest.raises(ContractError):
        OrdinalResultContract.from_dict({k: v for k, v in result.items() if k != "llnull"})


def _score_in_cut_coordinates(x, levels, link, theta):
    """Differentiate the two CDFs independently at the displayed estimates."""
    eta = x @ theta[:x.shape[1]]
    bounds = np.r_[-np.inf, theta[x.shape[1]:], np.inf]
    lower, upper = bounds[levels] - eta, bounds[levels + 1] - eta
    law = stats.logistic if link == "logit" else stats.norm
    p = np.where(lower < 0, law.cdf(upper) - law.cdf(lower), law.sf(lower) - law.sf(upper))
    assert np.all(p > 0)
    left, right = law.pdf(lower) / p, law.pdf(upper) / p
    cuts = np.arange(1, len(bounds) - 1)
    derivatives = np.where(levels[:, None] + 1 == cuts, right[:, None], 0.0)
    derivatives -= np.where(levels[:, None] == cuts, left[:, None], 0.0)
    return np.r_[x.T @ (left - right), derivatives.sum(axis=0)]


@pytest.mark.parametrize("source", REFERENCES)
def test_coefficients_and_errors_match_the_external_optima_without_adjusting_them(pair, source):
    (y, link), full, reduced = pair
    result, kernel = _read(full, PACKET), _read(full, KERNEL)
    estimates = np.array([term["estimate"] for term in result["coefficients"].values()])
    errors = np.array([term["std_error"] for term in result["coefficients"].values()])
    raw = REFERENCES[source][y, link]
    size = len(estimates)
    assert np.max(abs((estimates - raw[10:10+size]) / raw[10+size:])) < 1e-11
    np.testing.assert_allclose(errors, raw[10+size:], rtol=1e-12, atol=0)
    np.testing.assert_array_equal(np.sqrt(np.diag(kernel["vcov"])), errors)
    np.testing.assert_allclose([result[key] for key in SUMMARY], raw[:len(SUMMARY)], rtol=1e-11, atol=0)
    assert abs(result["llf"] - raw[0]) < 1e-11
    assert abs(_read(reduced, PACKET)["llf"] - raw[7]) < 1e-11
    assert result["fit_policy_version"] >= 3
    assert kernel["likelihood_definition"]["fit_policy_version"] == result["fit_policy_version"]
    score = _score_in_cut_coordinates(DATA[["x", "z"]].to_numpy(), DATA[y].to_numpy()-1, link, estimates)
    assert np.max(abs(score * errors)) < 1e-8


def _random_ordered(seed, link, mixed_units):
    rng = np.random.default_rng(seed)
    n = 260 + 43 * seed
    p = 1 + seed % 4
    x = rng.normal(size=(n, p))
    noise = rng.normal(size=n) if link == "probit" else rng.logistic(size=n)
    latent = x @ rng.uniform(-0.7, 0.7, size=p) + noise
    levels = np.searchsorted(np.linspace(-0.9, 1.05, 2 + seed % 5), latent)
    if mixed_units:
        x *= np.exp2(np.linspace(-43, 40, p))
    return pd.DataFrame(x, columns=[f"score{i}" for i in range(p)]), levels


@pytest.mark.parametrize("seed", range(1, 9))
@pytest.mark.parametrize("link", ["logit", "probit"])
@pytest.mark.parametrize("optimizer", ["bfgs", "lbfgs"])
@pytest.mark.parametrize("mixed_units", [False, True])
def test_the_likelihood_is_stationary_at_the_reported_point(seed, link, optimizer, mixed_units):
    from workbench.engine.packs.v186_model_families.runtime import _at_cut_points, _fit_ordered

    x, levels = _random_ordered(seed, link, mixed_units)
    model, fit = _fit_ordered(levels, x, link, {"optimizer": optimizer, "maxiter": 100})
    displayed = _at_cut_points(fit, x.shape[1])
    score = _score_in_cut_coordinates(x.to_numpy(), levels, link, displayed.params)
    assert np.max(abs(score * displayed.bse)) < 1e-8, "Continue until the score is small in every reported coordinate"
    assert np.all(np.diff(displayed.params[x.shape[1]:]) > 0)
    assert np.isfinite(displayed.cov_params()).all()
    assert displayed.llf == pytest.approx(model.loglike(fit.params), abs=1e-10)
    assert fit.mle_settings["optimizer"] == optimizer


@pytest.mark.parametrize("link", ["logit", "probit"])
def test_curvature_is_the_negative_derivative_of_the_score(link):
    from workbench.engine.packs.v186_model_families.runtime import _at_cut_points, _fit_ordered

    x, levels = _random_ordered(7, link, False)
    _, fit = _fit_ordered(levels, x, link, {})
    displayed = _at_cut_points(fit, x.shape[1])
    theta = displayed.params
    score = lambda v: _score_in_cut_coordinates(x.to_numpy(), levels, link, v)
    h = 0.0001
    rows = []
    for step in np.eye(len(theta)) * h:
        rows.append((score(theta + 2*step) - 8*score(theta + step) +
                     8*score(theta - step) - score(theta - 2*step)) / (12*h))
    np.testing.assert_allclose(np.asarray(rows) @ displayed.cov_params(), np.eye(len(theta)), rtol=0, atol=1e-9)


def test_intermediate_policy_reruns_without_refinement(tmp_path_factory, monkeypatch):
    from workbench.contracts.model import result_versions

    with monkeypatch.context() as patch:
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", 2)
        old = _fit(tmp_path_factory.mktemp("before_refinement"), "five", "probit")
    new = _fit(tmp_path_factory.mktemp("refined"), "five", "probit")
    assert _read(old, PACKET)["fit_policy_version"] == 2 < _read(new, PACKET)["fit_policy_version"]
    assert _read(old, KERNEL)["params"] != _read(new, KERNEL)["params"]
    again = _rerun(old, {})
    for name in (PACKET, KERNEL, "model_results/diagnostics_ordinal_logit_1.json"):
        assert (again / name).read_bytes() == (old / name).read_bytes()


def test_refuse_when_rounding_of_the_displayed_cut_points_loses_the_optimum():
    from workbench.engine.packs.v186_model_families.runtime import _fit_ordered

    x, levels = _random_ordered(5, "logit", False)
    x["score0"] += 2.0**46
    with pytest.raises(ValueError, match="(?i)optimum.*score0.*center"):
        _fit_ordered(levels, x, "logit", {})


@pytest.mark.parametrize("labels", [("01", "02", "03"), ("1", "02", "3"), ("01", "1", "02")])
def test_an_invalid_level_mapping_is_not_evidence_of_separation(tmp_path, labels):
    from workbench.artifacts import read_json

    source = tmp_path / "padded.csv"
    frame = DATA.assign(rating=DATA.three.map(dict(enumerate(labels, 1))))
    frame[["rating", "x", "z"]].to_csv(source, index=False)
    project = create_project(tmp_path, "labels").root
    for explicit in (False, True):
        options = {"outcome_order": list(labels)} if explicit else {}
        result = run_workflow(project, [source], mode="auto", model_type=FAMILY, y="rating", x=["x", "z"],
                              model_options=options)
        run = project / "runs" / result["run_id"]
        if explicit:
            assert result["status"] == "completed"
            assert _read(run, PACKET)["outcome_levels"] == list(labels)
            assert _read(run, PACKET)["llf"] == pytest.approx(REFERENCES["r"]["three", "logit"][0], abs=1e-11)
        else:
            assert result["status"] in {"failed", "blocked"}
            message = str(read_json(run / "errors.json")["issues"])
            assert all(part in message for part in ("outcome_order", "rating", "02"))
            assert "separated" not in message


@pytest.mark.parametrize("optimizer", ["lbfgs", "bfgs"])
def test_a_failed_fit_does_not_silently_exceed_its_iteration_budget(optimizer):
    from workbench.engine.packs.v186_model_families.runtime import _fit_ordered

    x, y = _random_ordered(7, "probit", False)
    with pytest.raises(ValueError, match="optimum.*score1.*Iteration limit"):
        _fit_ordered(y, x, "probit", {"optimizer": optimizer, "maxiter": 1})


@pytest.mark.parametrize("case", ["sparse", "near", "shift", "tails"])
@pytest.mark.parametrize("link", ["logit", "probit"])
def test_sparse_levels_near_aliases_offsets_and_tails_are_certified(case, link):
    from workbench.engine.packs.v186_model_families.runtime import _at_cut_points, _fit_ordered

    x, levels = _random_ordered(7, link, False)
    if case == "sparse":
        levels[levels > 1] = 1
        levels[7] = 2
    if case == "near":
        x["near"] = x.score0 + np.random.default_rng(17).normal(size=len(x)) * 0.003
    if case == "shift":
        x["score0"] += 100
    if case == "tails":
        x.loc[[1, 2], "score0"] = [16, -14]
    _, fit = _fit_ordered(levels, x, link, {})
    public = _at_cut_points(fit, x.shape[1])
    score = _score_in_cut_coordinates(x.to_numpy(), levels, link, public.params)
    assert max(abs(score * public.bse)) < 1e-8
    assert np.linalg.eigvalsh(public.cov_params()).min() > 0
