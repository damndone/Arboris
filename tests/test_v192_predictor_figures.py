"""A fit is complete with the figures of the predictors it fitted, whatever their type or original name."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from tests.test_data_column_cast import _source_project
from tests.test_egress_attributed_values import _wire
from tests.workflow_fixtures import workflow_step
from workbench import visualization
from workbench.agent.context_tools_support.figures import _bounded_model_figure_numeric_source
from workbench.agent.workflow import WorkflowExecutionError, WorkflowExecutor, compile_workflow
from workbench.agent.workflow_runtime import build_workflow_step_executor
from workbench.column_types import LOSSY, RECORD_KEY, applying
from workbench.contracts.model.family import model_family_contract
from workbench.egress import EgressPolicy, save_policy
from workbench.econometrics.fit_support import fitted_predictors
from workbench.figure_plans import ensure_figures, predictor_categories
from workbench.services.workflow_runtime_parts.models import branch_evidence

ROWS = 60


def _frame():
    draw = np.random.default_rng(11)
    return pd.DataFrame({
        "outcome": draw.normal(size=ROWS) + np.arange(ROWS) / 20,
        "Load": draw.normal(size=ROWS),
        "rate_": draw.normal(size=ROWS),
        "site": np.tile(["Kiln", "Quay", "Moor"], ROWS // 3),
        "地点": np.tile(["东", "西"], ROWS // 2),
        "batch": np.tile(["01", "02", "x3"], ROWS // 3),
        "lot": [f"lot {index % 18:02d}" for index in range(ROWS)],
        "half": np.repeat(["am", "pm"], ROWS // 2),
        "solo": ["only"] + ["rest", "other"] * 29 + ["rest"],
    })


@pytest.fixture(params=["legacy", "independent"])
def plotted_frame(monkeypatch, request):
    from workbench.contracts.model import result_versions

    frame = _frame()
    if request.param == "legacy":
        monkeypatch.setattr(result_versions, "CURRENT_FIT_POLICY", 4)
    else:
        frame["lot"] = np.random.default_rng(11).permutation(frame.lot)
    return frame


def _fit(tmp_path, branch, *, frame=None, **spec):
    frame = _frame() if frame is None else frame
    root, run_id, artifact = _source_project(tmp_path, frame)
    draft = compile_workflow(
        workflow_id="wf-predictor-figures", target={"run_id": run_id, "node_ref": "stage:source", "artifact_id": artifact},
        preconditions={"context_version": "node-operation-context/v1", "context_fingerprint": "sha256:figures",
                       "active_head_run_id": run_id, "owner_resolution": "single_candidate"},
        steps=[workflow_step("fit", "model.genesis", {
            "model_family": "ols", "covariance": "robust",
            "branches": [{"branch_id": "main", "outcome": "outcome", **branch}], **spec})],
        available_columns=list(frame.columns))
    state = WorkflowExecutor(root).execute(draft, build_workflow_step_executor(root, draft))
    return root, state


def _run_root(root, state):
    assert state.status == "completed", state.steps["fit"].error
    return root / "runs" / state.steps["fit"].model_branches[0]["run_id"]


def _figures(run_root):
    records = json.loads((run_root / "artifacts_index.json").read_text())["artifacts"]
    return {record["artifact_id"] for record in records if "_vs_" in record["artifact_id"]}


@pytest.mark.parametrize(("branch", "fitted"), [
    ({"predictors": ["site"]}, ["site"]),
    ({"predictors": ["Load", "batch"]}, ["load", "batch"]),
    ({"predictors": ["rate_", "lot"]}, ["rate", "lot"]),
    ({"predictors": ["地点"]}, None),
    ({"predictors": ["Load"], "categorical": ["site"]}, ["load", "site_moor", "site_quay"]),
])
def test_a_fit_completes_with_the_figures_of_every_predictor_it_fitted(tmp_path, branch, fitted):
    run_root = _run_root(*_fit(tmp_path, branch))
    names = json.loads((run_root / "model_results/ols_1.json").read_text())["x_columns"]
    assert fitted is None or names == fitted
    assert _figures(run_root) == {f"{kind}_{name}" for name in names for kind in ("residuals_vs", "fitted_vs")}


def test_a_fit_by_group_completes_when_a_predictor_is_text(tmp_path):
    root, state = _fit(tmp_path, {"predictors": ["site"]}, by_group="half")
    assert _figures(_run_root(root, state)) == {"residuals_vs_site", "fitted_vs_site"}


def test_a_fit_without_one_of_its_figures_is_still_refused(tmp_path, monkeypatch):
    draw = visualization._save_predictor_diagnostic

    def skipping(plot_frame, predictor, y_column, *args, **options):
        if (predictor, y_column) != ("site", "fitted_values"):
            draw(plot_frame, predictor, y_column, *args, **options)

    monkeypatch.setattr(visualization, "_save_predictor_diagnostic", skipping)
    _, state = _fit(tmp_path, {"predictors": ["Load", "site"]})
    assert state.status != "completed"
    assert "missing required diagnostics: fitted_vs_site" in str(state.steps["fit"].error)


def test_a_fit_with_fewer_predictors_than_approved_is_refused(tmp_path):
    run_root = _run_root(*_fit(tmp_path, {"predictors": ["Load", "site"]}))
    family = model_family_contract("ols")
    branch_evidence(run_root, family, {}, ["Load", "site"], "fit")
    with pytest.raises(WorkflowExecutionError, match="fitted 2 of its 3 predictors"):
        branch_evidence(run_root, family, {}, ["Load", "site", "rate_"], "fit")


def test_a_text_predictor_is_drawn_by_category_with_every_fitted_row(tmp_path, monkeypatch, plotted_frame):
    drawn, save = {}, visualization._save

    def reading(fig, path, run_root, artifact_id, figures, **options):
        if artifact_id.startswith("residuals_vs_"):
            axes = fig.axes[0]
            drawn[artifact_id] = (len(axes.collections[0].get_offsets()), axes.get_title(), axes.get_xlabel(),
                                  [label.get_text() for label in axes.get_xticklabels()])
        save(fig, path, run_root, artifact_id, figures, **options)

    monkeypatch.setattr(visualization, "_save", reading)
    _run_root(*_fit(tmp_path, {"predictors": ["batch", "lot"]}, frame=plotted_frame))
    assert drawn["residuals_vs_batch"] == (ROWS, f"Residuals vs batch (N={ROWS})", "batch", ["01", "02", "x3"])
    rows, _, axis, labels = drawn["residuals_vs_lot"]
    assert (rows, axis) == (ROWS, "lot (18 categories, 1 in 2 labelled)")
    assert labels == [f"lot {index:02d}" for index in range(0, 18, 2)]


def test_a_run_saved_under_the_first_column_rule_is_drawn_under_it(tmp_path, monkeypatch):
    run_root = _run_root(*_fit(tmp_path, {"predictors": ["batch"]}))
    inputs = json.loads((run_root / "run_inputs.json").read_text())
    inputs["form"][RECORD_KEY] = LOSSY
    (run_root / "run_inputs.json").write_text(json.dumps(inputs))
    (run_root / "figures/rendered.json").unlink()
    drawn = []
    monkeypatch.setattr(visualization, "_save_predictor_diagnostic",
                        lambda plot_frame, *args, levels, **options: drawn.append((len(plot_frame), levels)))
    ensure_figures(run_root)
    assert drawn == [(ROWS * 2 // 3, None)] * 2


def test_the_agent_reads_residuals_by_category_without_a_single_row_value(tmp_path, plotted_frame):
    run_root = _run_root(*_fit(tmp_path, {"predictors": ["solo", "lot"]}, frame=plotted_frame))
    source = _bounded_model_figure_numeric_source(run_root, node_id="model:ols_1", artifact_id="residuals_vs_solo")
    assert source["kind"] == "residuals_vs_predictor_categories"
    assert [(item["category"], item["n"]) for item in source["categories"]] == [("rest", 30), ("other", 29)]
    assert (source["plotted_observations"], source["categories_omitted"], source["single_row_categories"]) == (ROWS, 1, 1)
    many = _bounded_model_figure_numeric_source(run_root, node_id="model:ols_1", artifact_id="residuals_vs_lot")
    assert (len(many["categories"]), many["categories_omitted"], many["single_row_categories"]) == (12, 6, 0)


def test_the_categories_of_a_restricted_column_never_reach_the_provider(tmp_path, monkeypatch):
    root, state = _fit(tmp_path, {"predictors": ["site"]})
    source = _bounded_model_figure_numeric_source(
        _run_root(root, state), node_id="model:ols_1", artifact_id="residuals_vs_site")
    assert "Kiln" in _wire(monkeypatch, root, source)
    save_policy(root, EgressPolicy(columns={"site": "restricted"}))
    assert not [name for name in ("Kiln", "Quay", "Moor") if name in _wire(monkeypatch, root, source)]


def test_a_figure_reads_a_column_under_the_rule_its_fit_used():
    frame = _frame()[["batch"]]
    assert list(predictor_categories(fitted_predictors(frame, ["batch"])["batch"]).categories) == ["01", "02", "x3"]
    with applying(LOSSY):
        lossy = fitted_predictors(frame, ["batch"])["batch"]
    assert predictor_categories(lossy) is None and int(lossy.notna().sum()) == ROWS * 2 // 3

@pytest.mark.parametrize("nested", ["batch", "solo"])
def test_a_new_analysis_refuses_nested_categories_before_drawing_an_unsupported_effect(tmp_path, nested):
    _, state = _fit(tmp_path, {"predictors": [nested, "lot"]})
    assert state.status == "failed"
    message = str(state.steps["fit"].error)
    assert "collinear" in message and nested in message and "lot" in message
