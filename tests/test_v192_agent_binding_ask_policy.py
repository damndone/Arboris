"""Ask surfaces policy denials while the saved plan is still editable."""
import asyncio
import json

import pytest

from tests.test_agent_plan_preflight import SESSION, fixture
from workbench.agent.permission_config import project_permission_rules


def set_rules(case, rules):
    (case.repository.root / "agent-permissions.json").write_text(json.dumps(rules))
    case.orchestrator.permission_rules = project_permission_rules(case.project_root)
    case.orchestrator.execution_mode = "ask"


def plan(case, operations, *, metadata=None):
    arguments = {
        "question": "Estimate a probability change and explain the result",
        "steps": [{"step_id": name, "title": name, "operation_ids": [operation]}
                  for name, operation in operations],
    }
    registry = case.orchestrator.tool_registry("chain-a")
    result = asyncio.run(registry.execute({"tool_call_id": "draft", "tool_id": "update_plan", "arguments": arguments},
                                         session_id=SESSION, metadata=metadata))
    assert result.ok, result
    return result.output


def test_ask_identifies_denied_step_before_the_first_operation(fixture):
    set_rules(fixture, {"deny": [{"class": "high"}, {"class": "external"}]})
    operations = [("fit", "model.genesis"), ("effect", "postestimation.margins"), ("write", "report.compose")]
    result = plan(fixture, operations)
    assert result["saved"] and result["plan"]["status"] == "draft"
    assert not result.get("requires_confirmation")
    [blocker] = result["preflight"]["blockers"]
    assert (blocker["step_id"], blocker["operation_id"], blocker["code"]) == ("fit", "model.genesis", "PROJECT_OPERATION_DENIED")
    assert "revise" in result["guidance"].lower()
    assert not result.get("recovery")  # No editable model in this project.
    assert fixture.orchestrator.operation_store.list_records() == []
    revised = plan(fixture, [("fit", "model.rerun"), *operations[1:]])
    assert revised["saved"] and not revised.get("preflight") and not revised.get("requires_confirmation")
    assert fixture.orchestrator.plan_store.current(SESSION).approved_version is None


@pytest.mark.parametrize("outcome", ["allow", "ask", "deny"])
def test_ask_only_marks_decided_denials(fixture, outcome):
    rule = {"class": "analyze", "operation_id": "test.proportions"}
    set_rules(fixture, {outcome: [rule]})
    result = plan(fixture, [("compare", "test.proportions")])
    assert result["saved"] and not result.get("requires_confirmation")
    if outcome == "deny":
        assert result["preflight"]["blockers"][0]["operation_id"] == "test.proportions"
        assert not result.get("recovery")
    else:
        assert not result.get("preflight")


def test_draft_only_suggests_a_permitted_refit_of_a_registered_model(tmp_path, monkeypatch):
    from tests import test_read_only_analysis
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    def source_project(path, frame):
        csv = path / "sample.csv"
        frame.assign(outcome=(frame["group"] == "b").astype(int)).to_csv(csv, index=False)
        root = create_project(path, "refit").root
        run = run_workflow(root, [csv], mode="auto", model_type="ols",
                           y="outcome", x=["wage"], covariance="unadjusted")
        return root, run["run_id"], "stage:source"

    monkeypatch.setattr(test_read_only_analysis, "_source_project", source_project)
    case = test_read_only_analysis._Fixture(tmp_path)
    set_rules(case, {"deny": [{"class": "high"}]})
    operations = [("fit", "model.genesis")]
    result = plan(case, operations)
    recovery = result["recovery"]
    assert recovery["operation_id"] == "model.rerun" and recovery["source_run_id"] == case.run_id
    assert recovery["model_nodes"] == ["model:ols_1"]
    assert case.orchestrator.operation_store.list_records() == []
    assert not plan(case, operations, metadata={"allowed_operations": ["operation.multi_step"]}).get("recovery")
    set_rules(case, {"deny": [{"class": "high"}, {"class": "derive", "operation_id": "model.rerun"}]})
    assert not plan(case, operations).get("recovery")
    set_rules(case, {"deny": [{"class": "high", "operation_id": "model.genesis"}]})
    assert not plan(case, operations).get("recovery")
