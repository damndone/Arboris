"""Approval-time checks use only the declared input, never a guessed replacement value."""
from types import SimpleNamespace

import pandas as pd
import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool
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
