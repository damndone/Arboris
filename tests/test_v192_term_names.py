"""A published coefficient needs both an identifiable estimate and an unambiguous name."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from test_v192_ordered_cut_points import FOLDER
from workbench.artifacts import initialize_artifact_index, read_json
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.econometrics.count_models import fit_glm, fit_negative_binomial
from workbench.econometrics.normalize import _labelled_values
from workbench.econometrics.panel_design import panel_ols_model
from workbench.econometrics.panel_iv import run_iv_2sls
from workbench.econometrics.runner import run_ols
from workbench.engine.packs.binary_models.runner import run_logit, run_probit
from workbench.engine.packs.count_regression.runner import run_poisson
from workbench.engine.packs.glm_extensions.runtime import run_glm_extension
from workbench.engine.packs.v186_model_families.runtime import fit_multinomial, fit_ordinal, fit_quantile
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


LEVELS = ["low", "middle", "top"]


@pytest.fixture(scope="module")
def data():
    frame = pd.read_csv(FOLDER / "ordered.csv", float_precision="round_trip")
    random = np.random.default_rng(152)
    intensity = np.exp(0.5 - 0.2 * frame.x + 0.3 * frame.z)
    return frame.assign(level=frame.three.map(dict(enumerate(LEVELS, 1))), yes=(frame.five >= 3).astype(int),
                        visits=random.poisson(intensity * random.gamma(2, 0.5, len(frame))),
                        claims=random.poisson(intensity) * random.binomial(1, 0.7, len(frame)))


def _run(folder, function, frame, y, x, **options):
    folder.mkdir(parents=True, exist_ok=True)
    initialize_artifact_index(folder)
    ctx = SimpleNamespace(data=SimpleNamespace(frame=frame), artifacts={
        "_normalized_y": y, "_normalized_x": x, "_model_options": options,
    })
    return function(ctx, SimpleNamespace(run_root=folder))[1]


@pytest.mark.parametrize("link", ["logit", "probit"])
@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("shift,scale", [(0, 2), (2**43, 1), (0, 2.0**-55), (2**36, 2.0**40)])
def test_ordered_refuses_non_unique_slopes_in_any_units(tmp_path, data, seed, link, shift, scale):
    one = np.random.default_rng(seed).integers(-45, 45, len(data)).astype(float)
    frame = data.assign(load=shift + one, size=scale * (one - 8 * (seed % 2)))
    with pytest.raises(ValueError, match="(?i)collinear") as caught:
        _run(tmp_path, fit_ordinal, frame, "level", ["load", "z", "size"], link=link, outcome_order=LEVELS)
    assert "load" in str(caught.value) and "size" in str(caught.value), "Name every aliased column"
    assert " z," not in str(caught.value)
    assert not (tmp_path / "model_results").exists()


@pytest.mark.parametrize("link", ["logit", "probit"])
@pytest.mark.parametrize("constant", [0, 1, -1.2e17])
def test_cut_points_absorb_a_constant_in_the_complete_sample(tmp_path, data, link, constant):
    frame = data.assign(fixed=float(constant))
    frame.loc[0, ["fixed", "z"]] = [21.0, np.nan]
    with pytest.raises(ValueError, match="(?i)collinear.*fixed"):
        _run(tmp_path, fit_ordinal, frame, "level", ["z", "fixed"], link=link, outcome_order=LEVELS)


def test_rank_is_checked_on_all_terms_together(tmp_path, data):
    frame = data.assign(mix=2 * data.x - 3 * data.z + 0.5)
    with pytest.raises(ValueError, match="(?i)collinear") as caught:
        _run(tmp_path, fit_ordinal, frame, "level", ["x", "mix", "z"], outcome_order=LEVELS)
    assert all(name in str(caught.value) for name in ("x", "mix", "z"))


@pytest.mark.parametrize("name", ["low/middle", "middle/top", "const"])
def test_the_ordered_result_and_its_diagnostics_do_not_overwrite_terms(tmp_path, data, name):
    with pytest.raises(ValueError, match="(?i)rename") as caught:
        _run(tmp_path, fit_ordinal, data.rename(columns={"x": name}), "level", [name, "z"], outcome_order=LEVELS)
    assert name in str(caught.value)
    assert not (tmp_path / "model_results").exists()


def test_a_private_code_is_not_a_public_cut_label(tmp_path, data):
    ordinary = _run(tmp_path / "one", fit_ordinal, data, "level", ["x", "z"], outcome_order=LEVELS)
    alternate = _run(tmp_path / "two", fit_ordinal, data.rename(columns={"x": "0/1"}),
                     "level", ["0/1", "z"], outcome_order=LEVELS)
    assert list(alternate["coefficients"]) == ["0/1", "z", "low/middle", "middle/top"]
    assert list(ordinary["coefficients"].values()) == list(alternate["coefficients"].values())


@pytest.mark.parametrize("function,y", [(fit_multinomial, "level"), (fit_quantile, "visits")])
def test_automatically_added_constant_is_not_overwritten(tmp_path, data, function, y):
    frame = data.rename(columns={"x": "const"})
    with pytest.raises(ValueError, match="(?i)const.*rename"):
        _run(tmp_path, function, frame, y, ["const", "z"])


def test_scoped_multinomial_labels_remain_unique_after_joining(tmp_path, data):
    frame = data.rename(columns={"x": "b:z"}).assign(choice=data.three.map({1: "a", 2: "a:b", 3: "base"}))
    with pytest.raises(ValueError, match="(?i)a:b:z.*rename"):
        _run(tmp_path, fit_multinomial, frame, "choice", ["b:z", "z"], base_category="base")


@pytest.mark.parametrize("operation", ["zero_inflated_poisson", "zero_inflated_negative_binomial",
                                      "hurdle_poisson", "hurdle_negative_binomial", "beta"])
def test_each_component_checks_its_own_design(data, operation):
    frame = data.rename(columns={"x": "const"})
    y = frame.three / 4 if operation == "beta" else frame.claims
    result = run_glm_extension("glm." + operation, y, frame, predictor_columns=["const", "z"])["result"]
    assert result["status"] == "rejected", "Refuse repeated term names before constructing parameter maps"
    assert "const" in result["message"] and "rename" in result["message"].lower()


@pytest.mark.parametrize("function,y", [(run_logit, "yes"), (run_probit, "yes"), (run_poisson, "visits")])
def test_formula_labels_are_checked_after_unquoting(data, function, y):
    with pytest.raises(ValueError, match="(?i)Intercept.*rename"):
        function(data.rename(columns={"x": "Intercept"}), y, ["Intercept", "z"], "example")


def test_a_quoted_negative_binomial_term_does_not_hide_the_intercept(data):
    with pytest.raises(ValueError, match="(?i)Intercept.*rename"):
        fit_negative_binomial(data.rename(columns={"x": "Intercept"}), 'visits ~ Q("Intercept") + z',
                              "example", y_column="visits")


def test_constants_are_not_reserved_words(data):
    frame = data.rename(columns={"x": "Intercept", "z": "const"})
    with pytest.raises(ValueError, match="(?i)Intercept.*rename"):
        run_ols(frame, "visits", ["Intercept", "const"], False, "example")
    result, _ = fit_glm(frame, 'visits ~ 0 + Q("Intercept") + Q("const")', "example", "poisson")
    assert list(result["coefficients"]) == ["Intercept", "const"]
    for operation in ["zero_inflated_poisson", "hurdle_poisson"]:
        packet = run_glm_extension("glm." + operation, frame.claims, frame, predictor_columns=["Intercept", "const"],
                                   intercept=False)["result"]
        assert packet["status"] == "completed"
        for terms in packet["coefficient_estimands"].values():
            assert list(terms) == ["Intercept", "const"]


def test_a_setting_cannot_hide_the_constant_that_ols_actually_adds(data):
    with applying_fit_policy({}):
        old, _ = run_ols(data, "visits", ["x", "z"], False, "example", intercept=False)
        assert old["intercept"] is False and "Intercept" in old["coefficients"]
    for name in ("x", "Intercept"):
        with pytest.raises(ValueError, match="intercept=False"):
            run_ols(data.rename(columns={"x": name}), "visits", [name, "z"], False, "example", intercept=False)


def test_repeated_final_names_in_arrays_and_series_are_never_silently_collapsed():
    names = ["band", 'Q("band")']
    for params in (pd.Series([1, 2], index=names), np.array([1, 2])):
        fit = SimpleNamespace(params=params, model=SimpleNamespace(exog_names=names))
        with pytest.raises(ValueError, match="(?i)band.*rename"):
            _labelled_values(fit, "params")
        with applying_fit_policy({}):
            assert _labelled_values(fit, "params") == {"band": 2}


def test_panel_and_iv_catch_conflicts_before_formula_expansion(data):
    frame = data.rename(columns={"x": "Intercept"})
    with pytest.raises(ValueError, match="(?i)Intercept.*rename"):
        panel_ols_model(None, frame, y="z", regressors=["Intercept"], entity_effects=False, time_effects=False)
    with pytest.raises(ValueError, match="(?i)Intercept.*rename"):
        run_iv_2sls(frame, "visits", ["z"], ["Intercept"], ["claims"], "example")


@pytest.mark.parametrize("model,columns,reason", [
    ("ordinal_logit", ["q", "twice"], "collinear"),
    ("multinomial_logit", ["const", "z"], "rename"),
])
def test_refusals_reach_a_real_run_without_a_partial_model(tmp_path, data, model, columns, reason):
    source = tmp_path / "source.csv"
    frame = data.assign(q=data.x, twice=data.x * 2, const=data.x)
    frame.to_csv(source, index=False)
    project = create_project(tmp_path, "refused").root
    try:
        run = run_workflow(project, [source], mode="auto", y="three", x=columns, model_type=model)
    except ValueError as exc:
        message = str(exc)
    else:
        assert run["status"] != "completed"
        message = str(read_json(project / "runs" / run["run_id"] / "errors.json")["issues"])
    assert reason in message.lower() and columns[0] in message, "Surface the cause and a concrete remedy"
    assert not list((project / "runs").glob("*/model_results/" + model + "_1.json"))


def test_canonical_anova_and_manova_labels_are_checked_before_mapping(data):
    from workbench.engine.packs.anova.estimation import fit_anova
    from workbench.engine.packs.multivariate.manova import fit_manova

    with pytest.raises(ValueError, match="(?i)Residuals.*rename"):
        fit_anova(data.rename(columns={"x": "Residuals"}), y="visits", x=["Residuals", "level"],
                  options={"sums_of_squares": 2, "categorical": ["level"]}, model_id="example")
    with pytest.raises(ValueError, match=r"(?i)C\(arm\).*rename"):
        fit_manova(data.rename(columns={"x": "C(arm)", "level": "arm"}), ["visits", "z"],
                   factor_columns=["arm"], covariate_columns=["C(arm)"], interaction_terms=[], intercept=True,
                   missing_policy="complete_case_v1")


@pytest.mark.parametrize("name", ["intercept", "group_time_interaction", "Intercept"])
def test_a_control_does_not_replace_a_fixed_effect(data, name):
    from workbench.engine.packs.linear_mixed_effects.input import prepare_lmm_input

    rows = np.arange(len(data))
    frame = data.rename(columns={"x": name}).assign(id=rows // 5, arm=rows // 5 % 2, visit=rows % 5)
    with pytest.raises(ValueError, match=f"(?i){name}.*rename"):
        prepare_lmm_input(frame, outcome="z", controls=[name], options={
            "subject_id": "id", "time": "visit", "group": "arm", "fit_method": "reml", "random_slope": False})


def test_propensity_and_survey_terms_include_their_constant(data):
    from workbench.engine.packs.matching.runtime import _fit_propensity
    from workbench.survey.adapters import glm_estimator_spec

    with pytest.raises(ValueError, match="(?i)const.*rename"):
        _fit_propensity(data[["x", "z"]].to_numpy(), data.yes.to_numpy(), SimpleNamespace(
            covariate_columns=["const", "z"], propensity_policy={"solver": "newton", "max_iter": 100, "tolerance": 1e-8}))
    with pytest.raises(ValueError, match="(?i)Intercept.*rename"):
        glm_estimator_spec(family="ols", glm_family="gaussian", y="visits", x=["(Intercept)", "z"])


def test_empty_and_nonfinite_predictors_are_rejected_before_the_rank_check(tmp_path, data):
    with pytest.raises(ValueError, match="MODEL_INPUT_TOO_SMALL"):
        _run(tmp_path, fit_ordinal, data.iloc[:0], "level", ["x", "z"])
    frame = data.copy()
    frame.loc[1, "z"] = np.inf
    with pytest.raises(ValueError, match="(?i)nonfinite.*z"):
        _run(tmp_path, fit_ordinal, frame, "level", ["x", "z"])


def test_legal_estimates_remain_bit_identical_under_the_uniqueness_check(tmp_path, data):
    for case, y in ((fit_ordinal, "three"), (fit_multinomial, "level"), (fit_quantile, "visits")):
        with applying_fit_policy({}):
            original = _run(tmp_path / "old", case, data, y, ["x", "z"])
        with applying_fit_policy({"fit_policy_version": 2}):
            current = _run(tmp_path / "new", case, data, y, ["x", "z"])
        for key in ("coefficients", "fits", "quantiles", "predicted_probabilities", "marginal_effects", "odds_ratios"):
            assert original.get(key) == current.get(key), f"Keep the original {key} for identifiable fits"


@pytest.mark.parametrize("source", ["r", "stata"])
def test_each_unidentified_term_agrees_with_dropping_one_column_in_both_oracles(data, source):
    from workbench.checks.fit_checks import undefined_columns

    u = np.round(data.x * 256)
    examples = {
        "plain": (u, u * 2), "shift": (u + 2**43, u - 8), "scale": (u, 2.0**-55 * u),
        "both": (u + 2**36, 2.0**40 * (u - 8)), "fixed": (u, np.full(len(u), -1e17)),
        "mix": (u, 3 * u - 5 * data.z + 1), "free": (u, data.x),
    }
    lines = (FOLDER / f"aliases-{source}.txt").read_text().splitlines()
    assert len(lines) == len(examples) + 2
    for name, rank, *flags in map(str.split, lines[:-2]):
        first, last = examples.pop(name)
        observed = undefined_columns(np.column_stack((first, data.z, last)), has_cut_points=True)
        assert observed == [i for i, flag in enumerate(flags) if int(flag)], (name, observed)
        assert bool(observed) == (int(rank) < 3)
    assert not examples
    reference = (FOLDER / f"likelihood-{source}.txt").read_text().splitlines()
    for link, omitted, ll in map(str.split, lines[-2:]):
        reduced = next(line.split() for line in reference if line.startswith(f"three {link} "))
        assert int(omitted) == 1
        assert float(ll) == pytest.approx(float(reduced[2]), abs=1e-11)


def test_legacy_duplicate_packets_are_not_reinterpreted(tmp_path, data):
    frame = data.rename(columns={"x": "const"})
    with applying_fit_policy({}):
        selected = _run(tmp_path, fit_multinomial, frame, "level", ["const", "z"])
        result = run_glm_extension("glm.zero_inflated_poisson", frame.claims, frame, predictor_columns=["const", "z"])
        assert len(selected["coefficients"]) == 4
        assert len(result["result"]["coefficient_estimands"]["count"]) == 2
    assert run_glm_extension("glm.zero_inflated_poisson", frame.claims, frame,
                             predictor_columns=["const", "z"])["result"]["status"] == "rejected"
