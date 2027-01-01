"""A terminal fit failure does not invalidate unrelated, authorized model branches."""
from tests.test_workflow_runtime import _compile, _frame, _uploaded_source
from tests.workflow_fixtures import model_branch, workflow_step
from workbench.agent.operation_outcome import outcome_text
from workbench.services.workflow import WorkflowExecutor, WorkflowStateStore
from workbench.services.workflow_operations import workflow_failure_message
from workbench.services.workflow_runtime import build_workflow_step_executor
from workbench.services.workflow_runtime_parts import models


def test_partial_fit_keeps_independent_results_on_disk_and_on_resume(tmp_path, monkeypatch):
    frame = _frame(60)
    project, run, table, _ = _uploaded_source(tmp_path, frame)
    steps = [workflow_step(f"fit{i}", "model.genesis", {
        "model_family": "ols", "covariance": "unadjusted",
        "branches": [model_branch(f"branch{i}", "outcome", ["rate_a" if i % 2 else "rate_b"])]
    }) for i in range(7)]
    steps[5]["depends_on"] = ["fit2"]
    draft = _compile((run, table), frame, workflow_id="independent-models", steps=steps)
    execute = build_workflow_step_executor(project, draft)
    dispatch = models.execute_genesis_draft
    wait = models._wait_for_run

    def refused(*args, **kwargs):
        if ":fit2:" in kwargs["idempotency_key"]:
            return {"run_id": "refused"}
        return dispatch(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(models, "execute_genesis_draft", refused)
        patch.setattr(models, "_wait_for_run", lambda root, key: {"status": "failed"} if key == "refused" else wait(root, key))
        assert WorkflowExecutor(project).execute(draft, execute).status == "failed"
    state = WorkflowStateStore(project, draft.workflow_id).current(draft)
    assert state.steps["fit2"].status == "failed"
    assert state.steps["fit5"].status == "blocked"
    rendered = outcome_text({"operation_id": "operation.multi_step", "status": "failed",
                             "error": {"message": workflow_failure_message(state)}})
    assert "Nothing it would have produced exists" not in rendered
    assert all(s["step_id"] in rendered for s in steps)
    for key in ("fit0", "fit1", "fit3", "fit4", "fit6"):
        step = state.steps[key]
        assert step.status == "completed"
        branch, = step.model_branches
        assert (project / "runs" / branch["run_id"] / "model_results/ols_1.json").is_file()
    retried = []

    def retry(step, previous):
        retried.append(step.step_id)
        return execute(step, previous)

    assert WorkflowExecutor(project).execute(draft, retry).status == "completed"
    assert retried == ["fit2", "fit5"]
