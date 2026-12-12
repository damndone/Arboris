"""Approval-time checks use only the declared input, never a guessed replacement value."""
from types import SimpleNamespace

import pandas as pd
import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool
from tests.test_manual_operations import _confirm, client
from tests.test_v192_agent_chain_two_period import design_fixture
from workbench.agent.plan_preflight import check_workflow_inputs
from workbench.contracts.common.errors import OperationValidationError
from workbench.research_intents import compile_intent


def network(columns, nodes):
    return {"step_id": "ties", "operation_id": "network.centrality",
            "spec": {"input_mode": "frame", "column_bindings": {"matrix_columns": columns, "label_column": "label"},
                     "options": {"input_form": "adjacency_matrix", "nodes": nodes}}}


def sample(value):
    return {"step_id": "sample", "operation_id": "data.subset",
            "spec": {"filters": [{"column": "category", "op": "eq", "value": value}]}}


@pytest.mark.parametrize("step,reason", [
    (network(["north", "south"], ["North"]), "row order"),
    (network(["south", "north"], ["north"]), "exact"),
    (sample("b lue"), "filter"),
])
def test_invalid_source_roles_never_reach_approval(tmp_path, monkeypatch, step, reason):
    frame = pd.DataFrame({"category": ["secret_blue", "red"], "label": ["South", "North"],
                          "north": [1, 0], "south": [0, 1]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    request = _arguments(case, [step])
    request["target"].pop("artifact_id")
    denied = _execute_tool(case, "run_operation", request)
    assert not denied.ok, "Check the normalized direct input before requesting confirmation"
    assert reason in str(denied.error_details) and "secret_blue" not in str(denied.error_details)
    spec = step["spec"]
    intent = {"design": "compose", "goals": [{"capability": step["operation_id"],
              "bindings": {**spec["column_bindings"], "options": spec["options"]} if "column_bindings" in spec else spec}]}
    with pytest.raises(OperationValidationError, match=reason):
        compile_intent(intent, {}, frame)


@pytest.mark.parametrize("step", [network(["south", "north"], ["North"]), sample("red")])
def test_valid_steps_keep_their_review_policy(tmp_path, monkeypatch, step):
    from workbench.http.agent_operation_routes import _run_read_only_proposal

    frame = pd.DataFrame({"category": ["blue", "red"], "label": ["South", "North"],
                          "north": [1, 0], "south": [0, 1]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.read_only_runner = lambda proposal, actor=None: _run_read_only_proposal(
        case.project_root, case.orchestrator, proposal, actor)
    ready = _execute_tool(case, "run_operation", _arguments(case, [step]))
    expected = "requires_confirmation" if step["operation_id"] == "data.subset" else "executed"
    assert ready.ok and ready.output.get(expected), ready.output


def test_derived_steps_keep_their_own_source():
    frame = pd.DataFrame({"category": ["blue", "red"]})
    later = sample("created_later")
    later["spec"]["source"] = {"from_step": "upstream", "output": "produced_dataset"}
    checks = []
    check_workflow_inputs([SimpleNamespace(**later, depends_on=["upstream"])], frame, checks)
    assert checks[0]["code"] == "UPSTREAM_SOURCE_PENDING", "Never test a derived role against the original frame"


def test_labeled_network_is_discoverable_and_bound_identically_in_preview_and_agent(client, tmp_path, monkeypatch):
    import json
    from tests.test_research_intents import target
    from workbench.mcp_client import connect
    from workbench.research_orchestration import capability_page

    entry, = capability_page(capability="network.centrality")["items"]
    assert "labeled_matrix" in entry["schema"]["properties"]["options"]["properties"]["input_form"]["enum"]
    frame = pd.DataFrame({"station": ["South", "North"], "north": [1, 0], "south": [0, 1]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.execution_policy = "proposal_only"
    root = str(case.project_root)
    bindings = {"matrix_columns": ["north", "south"], "label_column": "station",
                "options": {"input_form": "labeled_matrix", "nodes": ["north"]}}
    intent = {"design": "compose", "goals": [{"capability": "network.centrality", "bindings": bindings}]}
    body = {"request_id": "network", "target": target(case), "intent": intent}
    preview = client.post("/research/preview", params={"project_root": root}, json=body).json()
    assert preview["confirmation_required"] and not preview["operation_record_id"], preview
    with connect(root, case.run_id, "stage:source", case.artifact_id) as remote:
        detail, = remote.capabilities(capability="network.centrality")["items"]
        assert detail["schema"] == entry["schema"]
        review = remote.call_tool("arboris_preview_compose", intent)
        assert not review["isError"] and review["structuredContent"]["status"] == "awaiting_confirmation"
        assert "South" not in json.dumps(review)
    agent = _execute_tool(case, "run_operation", {"source": {"run_id": case.run_id, "node_ref": "stage:source"},
                                                 "intent": intent})
    assert agent.ok and agent.output["requires_confirmation"], agent
    assert agent.output["proposal"]["changes"]["steps"][0]["spec"] == preview["steps"][0]["spec"]
    result = _confirm(client, root, preview).json()
    assert result["status"] == "completed" and result["steps"][0]["artifact_refs"], result


def test_matrix_preflight_preserves_strict_form_and_checks_ties_before_approval():
    frame = pd.DataFrame({"label": ["South", "North"], "north": [1, 0], "south": [0, 1]})
    spec = network(["north", "south"], ["north"])["spec"]
    goal = {"capability": "network.centrality", "bindings": {**spec["column_bindings"], "options": spec["options"]}}
    intent = {"design": "compose", "goals": [goal]}
    with pytest.raises(OperationValidationError, match="row order.*labeled_matrix"):
        compile_intent(intent, {}, frame)
    spec["options"]["input_form"] = "labeled_matrix"
    for change, reason in [([1, 1], "self-ties"), ([0, 0], "not symmetric"), ([2, 0], "0 or 1")]:
        with pytest.raises(OperationValidationError, match=reason):
            compile_intent(intent, {}, frame.assign(north=change))


@pytest.mark.parametrize("options,reason", [
    ({"nodes": ["unknown"]}, "exact"), ({}, "self-ties"),
])
def test_edge_list_rejects_bad_identities_before_approval_and_dense_allocation(monkeypatch, options, reason):
    from workbench import network_analysis as network

    frame = pd.DataFrame({"origin": ["private_name", "b"], "destination": ["b", "c" if options else "b"]})
    bindings = {"source_column": "origin", "target_column": "destination",
                "options": {"input_form": "edge_list", **options}}
    intent = {"design": "compose", "goals": [{"capability": "network.centrality", "bindings": bindings}]}
    original = network.np.zeros

    def bounded(shape, *args, **kwargs):
        assert shape != (3, 3), "Reject unknown nodes before allocating the dense adjacency matrix"
        return original(shape, *args, **kwargs)

    monkeypatch.setattr(network.np, "zeros", bounded)
    with pytest.raises(OperationValidationError, match=reason) as caught:
        compile_intent(intent, {}, frame)
    assert "private_name" not in str(caught.value)
    with pytest.raises(network.NetworkInputError, match=reason):
        network.network_centrality(frame, {**bindings, **bindings["options"]})
