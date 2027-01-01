"""A fitted value and a response residual describe the same outcome on the same row."""
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.special import expit, ndtr

from test_v192_survey_models import MODELS, _packet, _settings
from test_v192_term_names import data
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.econometrics.runner import run_glm, run_logit, run_negative_binomial, run_poisson, run_probit
from workbench.visualization import _align_model_preview_frame, _model_diagnostic_sample

FITS = {
    "logit": (run_logit, "yes", expit, {}),
    "probit": (run_probit, "yes", ndtr, {}),
    "poisson": (run_poisson, "visits", np.exp, {}),
    "rate": (run_poisson, "visits", np.exp, {"exposure_col": "exposure"}),
    "nb2": (run_negative_binomial, "visits", np.exp, {}),
    "nb1": (run_negative_binomial, "visits", np.exp, {"dispersion": "constant"}),
    "fixed": (run_negative_binomial, "visits", np.exp, {"alpha": 0.5}),
    "glm-binary": (run_glm, "yes", expit, {"family_name": "binomial"}),
    "glm-poisson": (run_glm, "visits", np.exp, {"family_name": "poisson"}),
    "glm-nb": (run_glm, "visits", np.exp, {"family_name": "negative_binomial", "alpha": 0.5}),
}
VECTORS = ("fitted_values", "residuals", "linear_predictor")
METADATA = ("fitted_row_mask", "fitted_source_rows", "fitted_values_scale", "fit_policy_version")


def _assert_rows(packet, y, link, eta, source, selected):
    mu = np.asarray(packet["fitted_values"])
    residual = np.asarray(packet["residuals"])
    np.testing.assert_allclose(mu, link(eta), rtol=2e-14, atol=1e-15,
                               err_msg="Store the conditional mean including any exposure offset")
    np.testing.assert_array_equal(residual, y - mu)
    np.testing.assert_allclose(mu + residual, y, rtol=np.finfo(float).eps, atol=0)
    np.testing.assert_allclose(packet["linear_predictor"], eta, rtol=1e-13, atol=1e-14)
    assert packet["fit_policy_version"] >= 4 and packet["fitted_values_scale"] == "response"
    for key in VECTORS:
        assert packet[key + "_preview"] == packet[key][:500]
        assert _model_diagnostic_sample(packet, key) == (packet[key], len(y))
    actual = _align_model_preview_frame(source, packet, len(y))
    assert actual.index.equals(selected.index), "Use the fitted rows, not the first n records"


def _ordinary_frame(data):
    frame = data.assign(exposure=0.5 + data.x.abs())
    frame.loc[2, "x"] = np.nan
    frame.loc[11, ["yes", "visits"]] = np.nan
    frame.index = np.arange(len(frame)) * 7 + 91
    return frame


def _same_inference(current, prior):
    assert current["coefficients"].keys() == prior["coefficients"].keys()
    for term, row in current["coefficients"].items():
        for field in ("estimate", "std_error", "p_value", "ci_lower", "ci_upper"):
            assert row[field] == prior["coefficients"][term][field]


def _full_probability(current, prior, fit=None):
    assert current["fit_policy_version"] >= 6
    assert current["coefficients"].keys() == prior["coefficients"].keys()
    for i,(term, row) in enumerate(current["coefficients"].items()):
        previous = prior["coefficients"][term]
        for field in ("estimate","std_error","ci_lower","ci_upper"):
            assert row[field] == previous[field]
        if fit is not None:
            assert row["p_value"] == np.asarray(fit.pvalues)[i]
        assert round(row["p_value"],6) == previous["p_value"]


def reference_at_saved_estimates(previous, fitted):
    from scipy.stats import norm

    if not previous.get("exposure_col"):
        return previous
    assert fitted.method == "IRLS"
    legacy = np.asarray(fitted.cov_params())
    final = np.linalg.inv(-fitted.model.hessian(fitted.params, observed=False))

    def reference(covariance):
        fields = {}
        for term, estimate, se in zip(previous["coefficients"], fitted.params, np.sqrt(covariance.diagonal()), strict=True):
            half = norm.ppf(.975) * se
            fields[term] = dict(estimate=estimate, std_error=se, p_value=round(float(2 * norm.sf(abs(estimate/se))), 6),
                                ci_lower=estimate - half, ci_upper=estimate + half)
        return {"coefficients": fields}

    _same_inference(previous, reference(legacy))
    return reference(final)


@pytest.mark.parametrize("case", FITS)
def test_each_inverse_link_is_applied_once_without_changing_inference(data, case):
    function, y, link, options = FITS[case]
    source = _ordinary_frame(data)
    selected = source.dropna(subset=["x", "z", y])
    packet, fit = function(source, y, ["x", "z"], model_id="subject", **options)
    eta = fit.model.exog @ np.asarray(fit.params)[:3]
    if case == "rate":
        eta += np.log(selected.exposure.to_numpy())
    _assert_rows(packet, selected[y].to_numpy(), link, eta, source, selected)
    with applying_fit_policy({"fit_policy_version": 4}):
        previous, historical_fit = function(source, y, ["x", "z"], model_id="subject", **options)
    with applying_fit_policy({"fit_policy_version":5}):
        retained, _ = function(source,y,["x","z"],model_id="subject",**options)
    _same_inference(retained, reference_at_saved_estimates(previous, historical_fit))
    _full_probability(packet, retained, fit)
    for field in VECTORS:
        assert packet[field] == previous[field]
    packet = previous
    with applying_fit_policy({"fit_policy_version": 3}):
        old, _ = function(source, y, ["x", "z"], model_id="subject", **options)
    changed = {*VECTORS, *(key + "_preview" for key in VECTORS), *METADATA}
    assert {k: v for k, v in packet.items() if k not in changed} == {
        k: v for k, v in old.items() if k not in changed
    }, "Keep coefficients, SEs, tests, ratios and their limits bit-identical"
    assert "fitted_values_scale" not in old and "linear_predictor" not in old
    np.testing.assert_array_equal(old["fitted_values"], fit.fittedvalues)


def test_native_count_engine_keeps_its_response_mean_and_exposes_the_index(data):
    from workbench.econometrics.normalize import bind_native_predictions
    from workbench.engine.inference_kernels import recorded_inference_kernel
    from workbench.estimation_v2.poisson_product import resolve_poisson

    frame = _ordinary_frame(data)
    ctx = SimpleNamespace(requested_model_type="poisson", exposure_col=None, data=SimpleNamespace(frame=frame),
                          artifacts={"_covariance": "robust", "_normalized_y": "visits", "_poisson_x": ["z", "x"]})
    model_id, packet, fit = resolve_poisson(ctx)(ctx, SimpleNamespace(checkpoint=lambda: None))
    kernel = recorded_inference_kernel(ctx, model_id)
    with pytest.raises(ValueError, match="visits.*missing rows"):
        bind_native_predictions(packet, fit, frame, "visits", ["z", "x"], dict(kernel, estimation_sample_fingerprint=""))
    bind_native_predictions(packet, fit, frame, "visits", ["z", "x"], kernel)
    selected = frame.dropna(subset=["visits", "z", "x"])
    _assert_rows(packet, selected.visits.to_numpy(), np.exp, fit.model.exog @ fit.params, frame, selected)
    np.testing.assert_array_equal(packet["fitted_values"], fit.fittedvalues)
    np.testing.assert_array_equal(packet["residuals"], fit.resid)


def test_the_versioned_product_binds_native_predictions_to_the_same_rows(tmp_path, data):
    from workbench.artifacts import read_json
    from workbench.projects import create_project
    from workbench.orchestrator import run_workflow

    project = create_project(tmp_path, "native-predictions")
    frame = _ordinary_frame(data).reset_index(drop=True)
    source = tmp_path / "counts.csv"
    frame[["x", "z", "visits"]].to_csv(source, index=False)
    run = run_workflow(project.root, [source], mode="auto", y="visits", x=["z", "x"],
                       model_type="poisson", estimation_engine="v2", covariance="robust")
    root = project.root / "runs" / run["run_id"]
    assert run["status"] == "completed", read_json(root / "errors.json")
    result = read_json(root / "model_results/poisson_1.json")
    assert result["estimation_engine_versions"]["numerical_engine_version"] == "v2"
    selected = frame.dropna(subset=["visits", "z", "x"])
    eta = np.column_stack((np.ones(len(selected)), selected.z, selected.x)) @ np.array(
        [result["coefficients"][name]["estimate"] for name in ("Intercept", "z", "x")])
    _assert_rows(result, selected.visits.to_numpy(), np.exp, eta, frame, selected)


@pytest.mark.parametrize("case,model", [(c, m) for c in ("full", "domain", "provided", "equal") for m in MODELS]
                         + [("exposure", "poisson")])
def test_survey_vectors_come_only_from_the_primary_design_fit(tmp_path, case, model):
    frame, _ = _settings(case)
    frame.loc[3, "x2"] = np.nan
    _, packet = _packet(tmp_path, model, case=case, data=frame)
    selected = frame.dropna(subset=["x2"])
    if case == "domain":
        selected = selected[selected.subpop.eq(1)]
    terms = packet["coefficients"]
    eta = np.column_stack((np.ones(len(selected)), selected.x1, selected.x2)) @ np.array(
        [terms[t]["estimate"] for t in ("Intercept", "x1", "x2")]
    )
    if case == "exposure":
        eta += np.log(selected.duration.to_numpy())
    _assert_rows(packet, selected[MODELS[model]].to_numpy(), FITS[model][2], eta, frame, selected)


def test_bounded_vectors_remain_consistent_at_the_full_sequence_ceiling(data, monkeypatch):
    from workbench.econometrics import normalize

    monkeypatch.setattr(normalize, "FULL_SEQUENCE_LIMIT", len(data))
    packet, fit = run_logit(data, "yes", ["x", "z"], model_id="m")
    for key in VECTORS:
        assert key not in packet
        assert _model_diagnostic_sample(packet, key) == (packet[key + "_preview"], len(data))
    mu = packet["fitted_values_preview"]
    assert len(mu) == 500
    np.testing.assert_array_equal(mu, fit.predict()[:500])
    np.testing.assert_array_equal(packet["residuals_preview"], data.yes[:500] - mu)


def test_a_pooled_fit_or_public_summary_never_inherits_single_data_vectors():
    from workbench.agent.context_tools_support.summaries_public_values import _bounded_public_result_value
    from workbench.engine.stages.mi_pooling import SINGLE_FIT_FIELDS

    raw = {*VECTORS, *(key + "_preview" for key in VECTORS), "fitted_row_mask"}
    assert raw.issubset(SINGLE_FIT_FIELDS), "Omit even identical vectors from imputed fits"
    public = _bounded_public_result_value({"id": "m", **dict.fromkeys(raw, [1, 0])})
    assert public == {"id": "m"}, "Keep raw rows and preview values out of Agent summaries"


@pytest.mark.parametrize("case", FITS)
def test_readers_distinguish_an_old_index_from_a_response_fit(data, case):
    from workbench.contracts.model.presentation import fitted_value_label
    from workbench.report_view_model import fit_settings

    function, y, link, options = FITS[case]
    expected = "Predicted probability" if y == "yes" else "Expected count"
    source = data.assign(exposure=0.5 + data.x.abs())
    with applying_fit_policy({}):
        old, _ = function(source, y, ["x", "z"], model_id="m", **options)
    new, _ = function(source, y, ["x", "z"], model_id="m", **options)
    linear = case in {"logit", "probit", "poisson", "nb1", "nb2"}
    assert fitted_value_label(old) == ("Linear predictor (legacy)" if linear else expected)
    assert fitted_value_label(new) == expected
    assert ("linear predictor" in fit_settings(old).get("method_notice", "")) == linear
    assert fit_settings(new)["fit_policy_version"] >= 4
    assert "fitted_values_scale" not in old


def test_grouped_probability_plot_uses_all_actual_classes_after_missing_rows(data, tmp_path, monkeypatch):
    from unittest.mock import Mock
    from workbench import visualization as plots

    source = _ordinary_frame(data)
    packet, _ = run_probit(source, "yes", ["x", "z"], model_id="m")
    axes = Mock()
    monkeypatch.setattr(plots.plt, "subplots", lambda: (Mock(), axes))
    monkeypatch.setattr(plots, "_save", lambda *_: None)
    plots._plot_pred_prob_by_class(source, "yes", [("m", packet)], tmp_path, tmp_path, {})
    observed = source.dropna(subset=["yes", "x", "z"])
    for level, bars in enumerate(axes.hist.call_args_list):
        np.testing.assert_array_equal(bars.args[0], np.asarray(packet["fitted_values"])[observed.yes == level])
    assert axes.hist.call_count == 2
    axes.set_xlabel.assert_called_once_with("Predicted probability")
    with applying_fit_policy({}):
        old, _ = run_probit(data, "yes", ["x", "z"], model_id="m")
    axes.reset_mock()
    plots._plot_pred_prob_by_class(data, "yes", [("m", old)], tmp_path, tmp_path, {})
    axes.set_xlabel.assert_called_once_with("Linear predictor (legacy)")
    for corruption in ("", "!!!", "00" * 88, "ff" * 88):
        broken = dict(packet, fitted_row_mask=corruption)
        with pytest.warns(RuntimeWarning, match="Cannot align"):
            plots._plot_pred_prob_by_class(source, "yes", [("m", broken)], tmp_path, tmp_path, {})
        with pytest.warns(RuntimeWarning, match="Cannot align"):
            assert plots._align_model_preview_frame(source, broken, len(observed)) is None
    assert axes.hist.call_count == 2


@pytest.mark.parametrize("case", ["nb2", "fixed", "glm-nb", "glm-poisson", "rate", "glm-binary", "probit"])
def test_diagnostic_axes_use_outcome_traits_and_distinguish_a_user_column(data, tmp_path, monkeypatch, case):
    from workbench import visualization as plots

    function, y, link, options = FITS[case]
    label = "Predicted probability" if y == "yes" else "Expected count"
    source = _ordinary_frame(data).rename(columns={"x": "residuals", "z": "fitted_values"})
    packet, _ = function(source, y, ["residuals", "fitted_values"], model_id="m", **options)
    model = [("m", packet)]
    axes = {}

    def record(fig, path, root, name, figures, **kwargs):
        axes[name] = fig.axes[0]
        plots.plt.close(fig)

    monkeypatch.setattr(plots, "_save", record)
    plots._plot_model_diagnostics(model, tmp_path, tmp_path, {})
    plots._plot_predictor_diagnostics(source, ["residuals", "fitted_values"], model, tmp_path, tmp_path, {})
    plots._plot_model_specific(source, tmp_path, tmp_path, {}, mt=packet["model_type"], model_results=model,
                               outcome_column=y, entity_column=None, time_column=None, iv_endog=None,
                               iv_instruments=None, did_event_study=None)
    assert ("pred_prob_by_class" in axes) == (y == "yes")
    assert ("outcome_counts" in axes) == (y == "visits")
    assert axes["residuals_fitted"].get_xlabel() == label
    assert axes["residuals_fitted"].get_ylabel() == "Response residuals"
    for key in ["fitted_values", "residuals"]:
        axis = axes["fitted_vs_" + key]
        assert axis.get_ylabel() == label
        np.testing.assert_array_equal(axis.collections[0].get_offsets()[:, 0], source.dropna(subset=[y, "residuals"])[key])


def test_figure_summaries_use_the_same_rows_units_and_preview_as_the_chart(data, tmp_path, monkeypatch):
    from workbench.agent.context_tools_support.figures import (
        _align_figure_context_rows, _bounded_model_figure_numeric_source,
    )
    from workbench.econometrics import normalize

    monkeypatch.setattr(normalize, "FULL_SEQUENCE_LIMIT", 510)
    source = _ordinary_frame(data)
    packet, _ = run_logit(source, "yes", ["x", "z"], model_id="m")
    aligned = _align_figure_context_rows(source.x, packet, 500)
    assert aligned.equals(source.dropna(subset=["yes", "x", "z"]).x.iloc[:500])
    assert _align_figure_context_rows(source.x, dict(packet, fitted_row_mask="ff"), 500) is None

    def summary(result):
        return _bounded_model_figure_numeric_source(tmp_path, node_id="model:m", artifact_id="residuals_fitted",
                                                    models=[result])

    facts = summary(packet)
    assert facts["fitted_axis"] == "Predicted probability" and facts["plotted_observations"] == 500
    assert facts["analysis_observations"] == 698
    assert facts["bins"][0]["fitted_min"] == min(packet["fitted_values_preview"])
    assert summary(dict(packet, residuals_preview=packet["residuals_preview"][:100])) is None
    with applying_fit_policy({}):
        legacy, _ = run_poisson(data, "visits", ["x", "z"], model_id="m")
    assert summary(legacy)["fitted_axis"] == "Linear predictor (legacy)"


@pytest.mark.parametrize("problem", ["empty", "nonfinite", "wrong_length", "unsorted", "duplicate"])
def test_invalid_predictions_refuse_before_publishing_a_partial_result(problem):
    from workbench.econometrics.normalize import attach_response_vectors

    values = np.arange(0 if problem == "empty" else 8, dtype=float)
    positions = np.arange(len(values))
    if problem == "unsorted":
        positions = positions[::-1]
    if problem == "duplicate":
        positions[1] = positions[0]
    index = values.copy()
    if problem == "nonfinite":
        index[3] = np.inf
    if problem == "wrong_length":
        index = index[1:]
    model = SimpleNamespace(endog=values, exog_names=("x",), endog_names="visits")
    fit = SimpleNamespace(model=model, nobs=len(values), predict=lambda which: index if which == "linear" else values)
    packet = {}
    with pytest.raises(ValueError, match="visits.*x") as caught:
        attach_response_vectors(packet, fit, source_rows=len(values), positions=positions)
    if problem == "nonfinite":
        assert "row 4" in str(caught.value)
    assert not packet



def _compare_predictions(case, folder=None):
    from pathlib import Path
    import pandas as pd

    root = Path(__file__).parent / "fixtures"
    oracle = {"glm-poisson": "poisson", "glm-binary": "logit", "glm-nb": "fixed"}.get(case, case)
    source = "nb1.csv" if oracle == "nb1" else "nb2.csv"
    frame = pd.read_csv(root / "count_models" / "reference" / source, float_precision="round_trip")
    frame = frame.assign(yes=(frame.y > 1).astype(int), visits=frame.y, exposure=0.5 + frame.x1.abs())
    function, y, link, options = FITS[case]
    packet, fit = function(frame, y, ["x1", "x2"], model_id="m", **options)
    matrix = np.column_stack((np.ones(len(frame)), frame.x1, frame.x2))
    beta = np.asarray(fit.params)[:3]
    offset = np.log(frame.exposure.to_numpy()) if oracle == "rate" else 0.0
    actual = np.column_stack([packet[k] for k in ("linear_predictor", "fitted_values", "residuals")])
    for program in ("r", "stata"):
        summary = (root / "fitted_values" / f"predict-{program}.txt").read_text()
        row = next(line.split()[1:] for line in summary.splitlines() if line.split()[0] == oracle)
        values = np.asarray(row, dtype=float)
        coefficients = values[:3]
        np.testing.assert_allclose(beta, coefficients, rtol=0, atol=1e-8)
        eta = matrix @ coefficients + offset
        reference = np.column_stack((eta, link(eta), frame[y] - link(eta)))
        moments = np.concatenate((reference.mean(axis=0), (reference ** 2).mean(axis=0)))
        np.testing.assert_allclose(moments, values[3:], rtol=1e-13, atol=2e-14)
        if folder is not None:
            raw = np.loadtxt(folder / f"{oracle}-{program}.txt")
            np.testing.assert_allclose(reference, raw, rtol=1e-13, atol=3e-15)
            reference = raw
        common_index = actual[:, 0] + matrix @ (coefficients - beta)
        correction = link(common_index) - link(actual[:, 0])
        adjusted = np.column_stack((common_index, actual[:, 1] + correction, actual[:, 2] - correction))
        np.testing.assert_allclose(adjusted, reference, rtol=1e-13, atol=3e-15)
        if folder is not None:
            print(case, program, len(frame), "raw", *np.max(abs(actual-reference), axis=0),
                  "common", *np.max(abs(adjusted-reference), axis=0), "beta", max(abs(beta-coefficients)))


@pytest.mark.parametrize("case", FITS)
def test_predictions_agree_with_both_independent_fits(case):
    _compare_predictions(case)


@pytest.mark.parametrize("model", MODELS)
def test_deferred_charts_use_saved_design_intervals_and_selected_observations(tmp_path, model, monkeypatch):
    from workbench import visualization as plots
    from workbench.agent.context_tools_support.figures import _bounded_model_figure_numeric_source
    from workbench.figure_plans import ensure_figures

    frame, _ = _settings("domain")
    frame.loc[3, "x2"] = np.nan
    selected = frame[frame.subpop.eq(1)].dropna(subset=["x2"])
    captured = {}
    save = plots._save

    def record(fig, target, root, key, figures, **options):
        axis = fig.axes[0]
        if key == "coef_plot":
            captured["intervals"] = {label.get_text(): segment[:, 0] for label, segment in
                                     zip(axis.get_yticklabels(), axis.collections[0].get_segments(), strict=True)}
        if key == "fitted_vs_x1":
            captured["rows"] = axis.collections[0].get_offsets().copy()
        if key in {"outcome_counts", "pred_prob_by_class"}:
            captured["histogram"] = sum(patch.get_height() for patch in axis.patches)
        save(fig, target, root, key, figures, **options)

    monkeypatch.setattr(plots, "_save", record)
    root, packet = _packet(tmp_path, model, case="domain", data=frame)
    ensure_figures(root)
    assert set(captured) == {"intervals", "rows", "histogram"}
    for name in ["x1", "x2"]:
        term = packet["coefficients"][name]
        bounds = [term["ci_lower"], term["ci_upper"]]
        np.testing.assert_allclose(captured["intervals"][name], bounds, rtol=0, atol=1e-15,
                                   err_msg="Plot the stored design interval, including its actual degrees of freedom")
    assert captured["histogram"] == len(selected)
    np.testing.assert_allclose(captured["rows"][:, 0], selected.x1, atol=0, rtol=1e-14)
    np.testing.assert_array_equal(captured["rows"][:, 1], packet["fitted_values"])
    facts = _bounded_model_figure_numeric_source(root, node_id="model:" + packet["model_id"],
                                                artifact_id="residuals_fitted")
    assert facts["analysis_observations"] == facts["plotted_observations"] == len(selected)


def test_diagnostic_computation_never_substitutes_a_prediction_for_a_missing_residual():
    from workbench.econometrics.diagnostics import compute_diagnostics

    fit = SimpleNamespace(nobs=40, fittedvalues=np.arange(40.0))
    with pytest.raises(ValueError, match="residual.*refit"):
        compute_diagnostics(fit, None, "partial")



@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("survey", [False, True])
def test_groups_align_after_filtering_the_source_before_and_inside_the_fit(tmp_path, model, survey):
    import pandas as pd
    from workbench.agent.context_tools_support.figures import _bounded_model_figure_numeric_source
    from workbench.artifacts import read_json
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    basis, design = _settings("full")
    data = pd.concat([basis] * 8, ignore_index=True)
    data["x1"] += np.random.default_rng(255).normal(0, .08, len(data))
    data["area"] = np.where(np.arange(len(data)) % 3, "east", "west")
    data.loc[[6, 19, 91], "x2"] = np.nan
    project = create_project(tmp_path, "group-predictions")
    source = tmp_path / "source.csv"
    data.to_csv(source, index=False)
    run = run_workflow(project.root, [source], mode="auto", y=MODELS[model], x=["x1", "x2"],
                       model_type=model, by_group={"column": "area"}, **(design if survey else {}))
    root = project.root / "runs" / run["run_id"]
    assert run["status"] == "completed", read_json(root / "errors.json")
    members = read_json(root / "model_results/collections/by_group.json")["members"]
    assert len(members) == 2
    for member in members:
        packet = read_json(root / member["result_ref"])
        expected = data[data.area.eq(member["key"])].dropna(subset=["x2"])
        rows = _align_model_preview_frame(data, packet, len(expected))
        assert rows is not None and rows.index.equals(expected.index)
        np.testing.assert_array_equal(packet["residuals"], expected[MODELS[model]].to_numpy() - packet["fitted_values"])
        facts = _bounded_model_figure_numeric_source(root, node_id="model:" + packet["model_id"],
                                                    artifact_id="residuals_vs_x1")
        assert facts and facts["analysis_observations"] == facts["plotted_observations"] == len(expected)


@pytest.mark.parametrize("case", FITS)
@pytest.mark.parametrize("wide", [False, True], ids=["numeric-text", "mixed-units"])
def test_residual_identity_survives_rescaling_or_an_uncertified_fit_is_refused(data, case, wide):
    function, y, link, options = FITS[case]
    frame = data.assign(exposure=data.x.abs() + .5)
    if wide:
        frame = frame.assign(x=frame.x * 2**-42, z=frame.z * 2**43)
    else:
        frame = frame.assign(x=frame.x.astype(str))
    try:
        packet, fit = function(frame, y, ["x", "z"], model_id="m", **options)
    except ValueError as exc:
        assert wide and case in {"nb1", "nb2"} and "NB_INFERENCE_UNCERTIFIED" in str(exc)
        return
    eta = fit.model.exog @ np.asarray(fit.params)[:3]
    if case == "rate":
        eta += np.log(frame.exposure.to_numpy())
    _assert_rows(packet, frame[y].to_numpy(), link, eta, frame, frame)


@pytest.mark.parametrize("model", [*MODELS, "negative_binomial"])
def test_opening_and_rerunning_the_legacy_fit_keeps_its_vectors(tmp_path, data, model, monkeypatch):
    import json

    from test_v192_engine_versions import _rerun
    from workbench.artifacts import read_json
    from workbench.contracts.model import result_versions
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project
    from workbench.services.results_service import read_model_results

    source = tmp_path / "legacy.csv"
    data[["x", "z", "yes", "visits"]].to_csv(source, index=False)
    project = create_project(tmp_path, "old-outcomes")
    outcome = "yes" if model in {"logit", "probit"} else "visits"

    def run():
        response = run_workflow(project.root, [source], mode="auto", y=outcome, x=["x", "z"], model_type=model)
        root = project.root / "runs" / response["run_id"]
        assert response["status"] == "completed", read_json(root / "errors.json")
        return root

    with monkeypatch.context() as patch:
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", 1)
        old = run()
    packet = f"model_results/{model}_1.json"
    kernel = f"model_results/inference_kernels/{model}_1.json"
    saved = (old / packet).read_bytes()
    original = read_json(old / packet)
    visible = read_model_results(old)[0]
    assert visible["fitted_values"] == original["fitted_values"]
    assert "linear predictor" in visible["method_notice"]
    rerun = _rerun(old, {})
    child = read_json(rerun / packet)
    assert "fitted_values_scale" not in child
    assert child["fitted_values"] == original["fitted_values"] and child["residuals"] == original["residuals"]
    current = run()
    with monkeypatch.context() as patch:
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", 4)
        updated = read_json(run() / packet)
    latest = read_json(current / packet)
    with monkeypatch.context() as patch:
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", 5)
        retained = read_json(run() / packet)
    _same_inference(retained, updated)
    _full_probability(latest, retained)
    assert latest["fitted_values_scale"] == "response" and latest["fitted_values"] == updated["fitted_values"]
    assert updated["fitted_values_scale"] == "response" and updated["fitted_values"] != original["fitted_values"]
    assert updated["coefficients"] == original["coefficients"]
    with monkeypatch.context() as patch:
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", 6)
        prior = run()
    _full_probability(read_json(prior / packet), retained)
    assert (old / kernel).read_bytes() == (rerun / kernel).read_bytes() == (prior / kernel).read_bytes()
    expected = dict(read_json(prior / kernel), fit_policy_version=7)
    assert (current / kernel).read_bytes() == json.dumps(expected, ensure_ascii=False, separators=(",", ":")).encode()
    for parent in (prior, current):
        replay = _rerun(parent, {})
        for name in (packet, kernel):
            assert (replay / name).read_bytes() == (parent / name).read_bytes()
    assert (old / packet).read_bytes() == saved


@pytest.mark.parametrize("exposure", [None, "duration"])
def test_the_count_fit_and_its_chart_read_numeric_text_in_the_same_units(data, exposure):
    source = data.assign(duration=data.x.abs() + 0.5)
    text = source.assign(x=source.x.astype(str))
    expected, _ = run_poisson(source, "visits", ["x", "z"], "m", exposure_col=exposure)
    actual, _ = run_poisson(text, "visits", ["x", "z"], "m", exposure_col=exposure)
    assert actual == expected
    assert text.x.equals(source.x.astype(str))
    categories = source.assign(x=np.select([data.x < 0, data.x < 1], ["2", "11"], default="23"))
    with applying_fit_policy({}):
        old, _ = run_poisson(categories.copy(), "visits", ["x", "z"], "m", exposure_col=exposure,
                             categorical_x={"x"})
        legacy_auto, _ = run_poisson(categories.copy(), "visits", ["x", "z"], "m", exposure_col=exposure)
    latest, fitted = run_poisson(categories.copy(), "visits", ["x", "z"], "m", exposure_col=exposure, categorical_x={"x"})
    with applying_fit_policy({"fit_policy_version": 4}):
        new, historical_fit = run_poisson(categories.copy(), "visits", ["x", "z"], "m", exposure_col=exposure, categorical_x={"x"})
    with applying_fit_policy({"fit_policy_version":5}):
        retained,_ = run_poisson(categories.copy(),"visits",["x","z"],"m",exposure_col=exposure,categorical_x={"x"})
    _same_inference(retained, reference_at_saved_estimates(new, historical_fit))
    _full_probability(latest, retained, fitted)
    assert latest["fitted_values"] == new["fitted_values"]
    assert len(legacy_auto["coefficients"]) == len(old["coefficients"]) == 4
    assert old["coefficients"] == new["coefficients"]


if __name__ == "__main__":
    from pathlib import Path
    import sys

    for case in FITS:
        _compare_predictions(case, Path(sys.argv[1]))
