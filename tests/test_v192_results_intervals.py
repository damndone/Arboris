"""Intervals must come from the fitted result and survive deferred rendering."""
from hashlib import sha256
import json

import numpy as np
import pytest

from test_v192_results_interpretation import CASES, data_for_reports
from test_v192_results_ratios import samples
from workbench import visualization as plots
from workbench.contracts.model import result_versions
from workbench.figure_plans import FIGURE_PLAN, ensure_figures
from workbench.orchestrator import run_workflow
from workbench.projects import create_project, create_run


@pytest.fixture
def output(tmp_path):
    return create_run(create_project(tmp_path, "Plots").root, mode="auto").root


@pytest.fixture
def captured(monkeypatch):
    artifacts = {}
    save = plots._save

    def record(fig, target, root, key, figures, **kwargs):
        if key in ("coef_plot", "event_study"):
            axis = fig.axes[0]
            artifacts[key] = {
                "title": axis.get_title(),
                "labels": [label.get_text() for label in axis.get_yticklabels()],
                "points": [(l.get_xdata(), l.get_ydata()) for l in axis.lines if l.get_marker() == "o"],
                "lines": [(c.get_label(), np.asarray(c.get_segments())) for c in axis.collections if hasattr(c, "get_segments")],
                "legend": axis.get_legend_handles_labels()[1],
            }
        if key == "event_study" and axis.get_legend() is not None:
            def geometry(event):
                legend = axis.get_legend().get_window_extent(event.renderer)
                artifacts[key]["overlap"] = legend.overlaps(axis.bbox)
                artifacts[key]["visible"] = all(fig.bbox.contains(x, y) for x, y in legend.get_points())
            fig.canvas.mpl_connect("draw_event", geometry)
        save(fig, target, root, key, figures, **kwargs)

    monkeypatch.setattr(plots, "_save", record)
    return artifacts


def run_case(tmp_path, samples, case):
    path = create_project(tmp_path, case).root
    source = tmp_path / (case + ".csv")
    if case == "cluster":
        data, model, y, x = "clusters", "ols", "amount", ["x"]
        options = dict(covariance="clustered", entity_col="firm")
    else:
        data, model, y, x, options, _ = CASES[case]
        if case == "did":
            options = dict(options, covariance="clustered")
    data_for_reports(samples)[data].to_csv(source, index=False)
    record = run_workflow(path, [source], mode="auto", model_type=model, y=y, x=x, **options)
    root = path / "runs" / record["run_id"]
    assert record["status"] == "completed", (root / "errors.json").read_text()
    return root, json.loads((root / "model_results" / (model + "_1.json")).read_bytes())


def digest(root, key):
    return sha256((root / "figures" / (key + ".png")).read_bytes()).hexdigest()


def segments(plot, kind):
    return next(points for label, points in plot["lines"] if kind.lower() in label.lower())


def test_cluster_limits_come_from_the_saved_t_interval_even_outside_the_analysis_context(samples, tmp_path, captured):
    root, packet = run_case(tmp_path, samples, "cluster")
    term = packet["coefficients"]["x"]
    bounds = [term["ci_lower"], term["ci_upper"]]
    np.testing.assert_allclose(bounds, [.00854470909671134, .459026219827537], rtol=0, atol=1e-13)
    with result_versions.applying_fit_policy({}):
        ensure_figures(root)
    plot = captured["coef_plot"]
    np.testing.assert_array_equal(plot["lines"][0][1][0, :, 0], bounds)
    assert "95%" in plot["title"] and "11" in plot["title"]
    assert json.loads((root / FIGURE_PLAN).read_bytes())["fit_policy_version"] >= 5
    saved = digest(root, "coef_plot")
    ensure_figures(root)
    assert digest(root, "coef_plot") == saved


@pytest.mark.parametrize("case", ["did", "simple", "interaction", "switching"])
def test_draw_every_saved_event_period_and_distinguish_pointwise_and_simultaneous(samples, tmp_path, captured, case):
    root, _ = run_case(tmp_path, samples, case)
    event = json.loads((root / FIGURE_PLAN).read_bytes())["options"]["did_event_study"]
    ensure_figures(root)
    plot = captured["event_study"]
    assert "pointwise" in " ".join(plot["legend"]).lower()
    assert "95%" in " ".join(plot["legend"])
    assert plot["visible"] and not plot["overlap"], "Place the complete legend outside the plotted confidence limits"
    pointwise = segments(plot, "pointwise")
    np.testing.assert_array_equal(pointwise[:, 0, 0], event["event_time"])
    if case == "did":
        saved = json.loads((root / "did_diagnostics.json").read_bytes())["event_study"]
        bounds = np.column_stack((saved["ci_lower"], saved["ci_upper"]))
        np.testing.assert_allclose(bounds[0], [-1.3093430493946, .606656642851801], rtol=0, atol=1e-13)
        np.testing.assert_array_equal(pointwise[:, :, 1], bounds)
        assert "59" in plot["title"] and len(plot["lines"]) == 1
    else:
        np.testing.assert_array_equal(pointwise[:, :, 1], event["pointwise_ci"])
        np.testing.assert_array_equal(segments(plot, "simultaneous")[:, :, 1], event["uniform_band"])
        assert "simultaneous" in " ".join(plot["legend"]).lower()
    if case == "switching":
        assert captured["coef_plot"]["lines"] == []
        assert "unavailable" in captured["coef_plot"]["title"].lower()
        assert len(captured["coef_plot"]["points"][0][0]) == 1
    assert digest(root, "event_study")


@pytest.mark.parametrize("case,key", [("cluster", "coef_plot"), ("did", "event_study")])
def test_unmarked_legacy_plans_keep_the_original_coordinates(tmp_path, samples, monkeypatch, captured, case, key):
    with monkeypatch.context() as legacy:
        legacy.setattr(result_versions, "CURRENT_FIT_POLICY", 4)
        root, packet = run_case(tmp_path, samples, case)
    plan = json.loads((root / FIGURE_PLAN).read_bytes())
    assert "fit_policy_version" not in plan
    ensure_figures(root)
    if case == "cluster":
        row = packet["coefficients"]["x"]
        estimate, se = row["estimate"], row["std_error"]
        axis = 0
    else:
        event = plan["options"]["did_event_study"]
        estimate, se, axis = event["coef"][0], event["se"][0], 1
    np.testing.assert_array_equal(captured[key]["lines"][0][1][0, :, axis],
                                  [estimate - 1.96 * se, estimate + 1.96 * se])


@pytest.mark.parametrize("invalid", [None, float("nan"), float("inf"), False, -2.5])
def test_one_absent_or_reversed_limit_cannot_hide_other_valid_intervals(output, captured, invalid):
    packet = {"fit_policy_version": 5, "inference_config": {"confidence_level": .925},
              "coefficients": {"x": {"estimate": 2, "std_error": 0.01, "ci_lower": -.2, "ci_upper": 8.15},
                               "y": {"estimate": 3, "std_error": 1., "ci_lower": -1, "ci_upper": invalid},
                               "z": {"estimate": 2.1, "ci_lower": 1, "ci_upper": 4},
                               "w": {"estimate": -2, "std_error": 12},
                               "na": {"estimate": float("inf"), "std_error": 12}}}
    plots._plot_model_diagnostics([("result", packet)], output / "figures", output, {})
    plot = captured["coef_plot"]
    assert plot["labels"] == ["x", "y", "z", "w"]
    assert "92.5%" in plot["title"] and "unavailable" in plot["title"].lower()
    np.testing.assert_array_equal(plot["lines"][0][1], [[[-.2, 0], [8.15, 0]], [[1, 2], [4, 2]]])
    np.testing.assert_array_equal(plot["points"][0][0], [2, 3, 2.1, -2])


def test_asymmetric_event_limits_are_never_rebuilt_from_standard_errors(output, captured):
    event = {"event_time": np.array([-4, -1, 1]), "estimate": [1., 2., 3.], "se": [100., 100., 100.],
             "pointwise_ci": [[.2, 1.7], [None, 5], [1, 9]], "uniform_band": [[-3, 3], [-4, 5], [-5, 10]],
             "confidence_level": .9}
    plots._plot_event_study(event, output / "figures", output, {})
    plot = captured["event_study"]
    assert "90%" in " ".join(plot["legend"])
    np.testing.assert_array_equal(segments(plot, "pointwise"), [[[-4, .2], [-4, 1.7]], [[1, 1], [1, 9]]])
    np.testing.assert_array_equal(segments(plot, "simultaneous")[:, :, 1], event["uniform_band"])
    assert "unavailable" in plot["title"].lower()


@pytest.mark.parametrize("extra", [{}, {"pointwise_ci": [[0, 2]]}, {"ci_lower": [-1, 2], "ci_upper": [0]},
                                   {"uniform_band": [[1], [2]]}])
def test_misaligned_event_bounds_leave_only_the_estimates(output, captured, extra):
    event = {"event_time": [-1, 1], "coef": [0., 2.], "se": [1., 2.], **extra}
    plots._plot_event_study(event, output / "figures", output, {})
    plot = captured["event_study"]
    assert not plot["lines"] and "unavailable" in plot["title"].lower()
    np.testing.assert_array_equal(plot["points"][0][1], [0, 2])

def test_one_ragged_series_loses_only_its_invalid_periods(output, captured):
    event = {"event_time": [-2, 0, 1], "estimate": [3, 4, 5], "pointwise_ci": [[1, 4], None, [2, 9]],
             "uniform_band": [[1, 7], [None], [None, 11]], "confidence_level": 90}
    plots._plot_event_study(event, output / "figures", output, {})
    plot = captured["event_study"]
    assert len(segments(plot, "pointwise")) == 2
    assert len(segments(plot, "simultaneous")) == 1
    assert "90%" in " ".join(plot["legend"])


def test_conflicting_levels_are_not_printed_or_repaired_by_guessing(output, captured):
    model = {"fit_policy_version": 5, "confidence_level": .9, "inference_config": {"confidence_level": .95},
             "coefficients": {"real": {"estimate": 4., "ci_lower": 3., "ci_upper": 5.}}}
    plots._plot_model_diagnostics([("model", model)], output / "figures", output, {})
    plot = captured["coef_plot"]
    assert "%" not in plot["title"]
    np.testing.assert_array_equal(plot["lines"][0][1][0, :, 0], [3, 5])


@pytest.mark.parametrize("limits", [{}, {"std_error": .4, "ci_lower": -1, "ci_upper": 3}])
def test_model_wide_suppression_precedes_any_coefficient_plot(output, captured, limits):
    packet = {"coefficients": {"offset": {"estimate": 1.0, **limits}},
              "inference_suppressed": {"check_id": "design", "reason": "No residual information."}}
    plots._plot_model_diagnostics([("result", packet)], output / "figures", output, {})
    assert "coef_plot" not in captured
    assert not (output / "figures/coef_plot.png").exists()
    assert packet["coefficients"]["offset"]["estimate"] == 1.0
