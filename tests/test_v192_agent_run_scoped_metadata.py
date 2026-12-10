"""Variable metadata belongs to the whole run: the Agent names any node of it, as the Variable view names none."""
from types import SimpleNamespace

import pytest

from workbench.agent.operations import OperationRegistry
from workbench.agent.orchestration_tools import OrchestrationTools
from workbench.agent.tools import _TOOL_NOTES


@pytest.fixture(scope="module")
def fitted_run(tmp_path_factory):
    from tests.test_agent_completion_sensitivity import _leverage_frame
    from workbench.agent.chains import ChainStore
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    root = tmp_path_factory.mktemp("metadata")
    project = create_project(root, "metadata")
    source = root / "data.csv"
    _leverage_frame().to_csv(source, index=False)
    run_id = run_workflow(project.root, [source], mode="auto", model_type="ols", y="rent", x=["density"])["run_id"]
    ChainStore(project.root / "workbench").create_root(chain_id="chain-a", run_family_id="f", active_head_run_id=run_id,
                                                       agent_session_id="s")
    return project.root, run_id


def _without_model_or_data(monkeypatch):
    """A run with neither a model nor data its saved request reproduces; a run with only data records from it."""
    from workbench.services import rerun_service

    monkeypatch.setattr(rerun_service, "editable_rerun_nodes", lambda *_: [])
    monkeypatch.setattr(rerun_service, "data_record_node", lambda *_: None)


def _resolved(root, arguments):
    notes: list[str] = []
    token = _TOOL_NOTES.set(notes)
    try:
        tools = SimpleNamespace(operation_registry=OperationRegistry(), data_operation_project_root=root)
        return OrchestrationTools._run_target_recorded(tools, arguments), notes
    finally:
        _TOOL_NOTES.reset(token)


def _edit(operation_id, run_id, node_ref):
    return {"operation_id": operation_id, "operation_version": "v1", "target": {"run_id": run_id, "node_ref": node_ref},
            "changes": {"labels": {"measurement_level": {"density": "scale"}}}}


def test_a_metadata_edit_named_on_a_data_node_is_recorded_from_the_node_the_variable_view_uses(fitted_run):
    """21 live refusals: metadata.edit on stage:cleaned was refused as a model.rerun target."""
    from workbench.services.rerun_service import run_record_node

    root, run_id = fitted_run
    resolved, notes = _resolved(root, _edit("metadata.edit", run_id, "stage:cleaned"))
    assert resolved["target"] == {"run_id": run_id, "node_ref": run_record_node(root, run_id)}
    assert resolved["target"]["node_ref"].startswith("model:") and "whole run" in notes[0]


def test_a_model_rerun_keeps_the_node_it_names(fitted_run):
    root, run_id = fitted_run
    arguments = _edit("model.rerun", run_id, "stage:cleaned")
    assert _resolved(root, arguments) == (arguments, [])


def test_the_contract_of_a_whole_run_operation_reads_on_any_node(fitted_run, monkeypatch):
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.context_tools_support.requests import InspectOperationContractRequest

    root, run_id = fitted_run
    request = InspectOperationContractRequest(request_id="r", owner_run_id=run_id, op_node_id="stage:cleaned",
                                              active_head_run_id=run_id, operation_id="metadata.edit")
    provider = NodeOperationContextProvider(root)
    contract = provider.inspect_operation_contract(request, operation_registry=OperationRegistry())["contract"]
    assert contract["applies_to"] == "the whole run" and contract["recorded_from"].startswith("model:")
    _without_model_or_data(monkeypatch)
    with pytest.raises(Exception, match="do not fit a model only to record it"):
        provider.inspect_operation_contract(request, operation_registry=OperationRegistry())


@pytest.mark.parametrize("operation_id,code", [("metadata.edit", "RUN_HAS_NO_EDITABLE_NODE: metadata.edit"),
                                                ("model.rerun", "MODEL_RERUN_TARGET_NOT_EDITABLE")])
def test_a_run_without_a_model_or_data_says_why_a_metadata_edit_cannot_be_recorded(fitted_run, monkeypatch, operation_id, code):
    from workbench.agent.operation_handlers.proposal_arguments import _require_editable_rerun_target
    from workbench.agent.tools import ToolVisibleError

    root, run_id = fitted_run
    _without_model_or_data(monkeypatch)
    with pytest.raises(ToolVisibleError, match=code):
        _require_editable_rerun_target(root / "runs" / run_id, run_id, _edit(operation_id, run_id, "stage:cleaned"))


def test_a_run_without_a_model_or_data_never_suggests_fitting_one_to_record_an_edit(fitted_run, monkeypatch):
    """Panel qr55-ask-4684a355: "Fit a model first" led the Agent to fit four models to record one level."""
    from workbench.agent.operation_handlers.proposal_arguments import _require_editable_rerun_target
    from workbench.agent.tools import ToolVisibleError

    root, run_id = fitted_run
    _without_model_or_data(monkeypatch)
    with pytest.raises(ToolVisibleError) as refused:
        _require_editable_rerun_target(root / "runs" / run_id, run_id, _edit("metadata.edit", run_id, "stage:cleaned"))
    message = str(refused.value)
    assert "Go on without the edit" in message and "Fit a model first" not in message
