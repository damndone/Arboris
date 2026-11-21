from tests.test_agent_plan_preflight import _arguments, _execute_tool, fixture
import pytest

from workbench.agent.orchestration_tools import OrchestrationTools
from workbench.agent.workflow_contract_parts.graph import validate_workflow_steps
from workbench.contracts.common.errors import OperationValidationError


def expand(changes):
    tools = OrchestrationTools()
    tools.context_provider = None
    return tools._canonicalize_workflow_arguments({"changes": changes})["changes"]


BINARY = {"id": "binary_response", "outcome": "adopted", "predictors": ["price", "income"]}


def test_binary_response_compiles_to_a_single_concrete_workflow():
    changes = expand({"playbook": BINARY})
    steps = changes["steps"]
    validate_workflow_steps(steps)
    assert [s["operation_id"] for s in steps] == [
        "model.genesis", "model.genesis", "postestimation.margins", "report.compose"]
    for step, family in zip(steps, ["logit", "probit"]):
        assert step["spec"]["model_family"] == family
        assert step["spec"]["branches"][0]["outcome"] == "adopted"
    assert steps[2]["spec"]["model_ref"] == "step:primary:main"
    assert set(steps[3]["depends_on"]) == {"primary", "sensitivity", "margins"}


@pytest.mark.parametrize("changes", [
    {"steps": [], "playbook": BINARY}, {"playbook": {**BINARY, "id": "unknown"}},
    {"playbook": {**BINARY, "unrecognized": 1}}, {"playbook": {**BINARY, "predictors": []}},
])
def test_invalid_or_ambiguous_playbooks_are_refused(changes):
    with pytest.raises(OperationValidationError):
        expand(changes)


def test_binary_response_executes_both_links_and_reports_real_margins(tmp_path):
    import numpy as np
    import pandas as pd

    from tests.test_data_column_cast import _source_project
    from tests.test_workflow_runtime import _compile
    from workbench.agent.workflow import WorkflowExecutor
    from workbench.agent.workflow_runtime import build_workflow_step_executor
    from workbench.lineage.run_inputs import write_run_inputs
    from workbench.lineage.upload_store import store_upload_bytes

    rng = np.random.default_rng(42)
    frame = pd.DataFrame({"adopted": rng.binomial(1, .5, 160),
                          "income": rng.normal(size=160), "price": rng.normal(size=160)})
    project, run, artifact = _source_project(tmp_path, frame)
    digest = store_upload_bytes(project, frame.to_csv(index=False).encode(), filename="survey.csv")
    write_run_inputs(project / "runs" / run, form={"model_type": "auto", "y": "", "x": ""},
                     upload={"sha256": digest, "filename": "survey.csv"}, rerun_of=None,
                     from_node=None, rerun_reason="initial", override_hash=None, dag_hash="survey")
    draft = _compile((run, artifact), frame, workflow_id="binary",
                     steps=expand({"playbook": BINARY})["steps"])
    state = WorkflowExecutor(project).execute(draft, build_workflow_step_executor(project, draft))
    assert state.status == "completed", {k: s.error for k, s in state.steps.items()}
    assert all(state.steps[k].artifact_ids for k in ("primary", "sensitivity", "margins", "report"))


@pytest.mark.parametrize("prepare_only", [False, True])
def test_one_model_call_yields_one_concrete_proposal(fixture, prepare_only):
    fixture.orchestrator.execution_policy = "proposal_only"
    args = _arguments(fixture, [])
    args["changes"] = {"playbook": {"id": "binary_response", "outcome": "event", "predictors": ["wage"]}}
    if prepare_only:
        args["prepare_only"] = True
    result = _execute_tool(fixture, "run_operation", args)
    assert result.ok, result
    if prepare_only:
        assert result.output["prepared"]
    else:
        assert result.output["requires_confirmation"]
        assert len(result.output["proposal"]["changes"]["steps"]) == 4
    assert fixture.orchestrator.operation_store.list_records() == []
