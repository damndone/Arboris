"""Reproduce a saved finite probability change through the script exporter."""
from dataclasses import replace
from pathlib import Path

import pytest

from workbench.agent.workflow import WorkflowExecutor, compile_workflow
from workbench.agent.workflow_runtime import build_workflow_step_executor
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.script_export.builder import build_script_plan
from workbench.script_export.plan import ScriptExportRefusal
from workbench.script_export.render import export_script
from test_script_export_executed_parameters import execute_completed_owner


@pytest.fixture(scope="module")
def binary_fit(tmp_path_factory):
    project = create_project(tmp_path_factory.mktemp("contrast"), "binary").root
    source = Path(__file__).parent / "fixtures/postestimation/data.csv"
    fit = run_workflow(project, [source], mode="auto", model_type="logit", y="yb", x=["x1","x2","x3"])
    assert fit["status"] == "completed", fit
    return project, fit["run_id"]


@pytest.fixture(scope="module", params=[
    (1.0, 0.14300969380761860, 0.01917449920282335),
    (-0.5, -0.08298604819255670, 0.01259964621104803),
    (0.0, 0.0, 0.0),
])
def contrast(binary_fit, request):
    project, run_id = binary_fit
    delta, estimate, se = request.param
    draft = compile_workflow(
        workflow_id=f"wf-script-change-{request.param_index}",
        target={"run_id": run_id, "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset"},
        preconditions={"context_version": "node-operation-context/v1",
                       "context_fingerprint": "sha256:script-finite-change", "active_head_run_id": run_id,
                       "owner_resolution": "single_candidate"},
        available_columns=["yb", "x1", "x2", "x3"],
        steps=[{"step_id": "change", "operation_id": "postestimation.discrete_change",
                "spec": {"model_ref": "model:logit_1", "variable": "x1", "delta": delta}}],
    )
    state = WorkflowExecutor(project).execute(draft, build_workflow_step_executor(project, draft))
    assert state.status == "completed", state.steps["change"].error
    return (project, run_id, "artifact:" + state.steps["change"].artifact_ids[0]), delta, estimate, se


@pytest.mark.parametrize("language", ["python", "r", "stata"])
def test_completed_contrast_export(contrast, language, monkeypatch):
    owner, delta, estimate, se = contrast
    plan = build_script_plan(*owner).plan
    step = plan.steps[-1]
    assert step.parameters["at"] == "observed_average"
    assert step.parameters["delta"] == delta
    assert step.parameters["variable"] == "x1"
    assert step.expected["coefficients"]["estimate"] == pytest.approx(estimate, abs=1e-10, rel=0)
    assert step.expected["std_errors"]["estimate"] == pytest.approx(se, abs=1e-10, rel=0)
    execute_completed_owner(*owner, language, monkeypatch)

    invalid_step = replace(step, parameters={**step.parameters, "at": "means"})
    invalid_plan = replace(plan, steps=(*plan.steps[:-1], invalid_step))
    with pytest.raises(ScriptExportRefusal, match="observed estimation rows"):
        export_script(invalid_plan, language, require_native=True)
