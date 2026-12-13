"""Ask surfaces policy denials while the saved plan is still editable."""
import asyncio
import json

import pytest

from tests.test_agent_plan_preflight import SESSION, _execute_tool, _exploration_step, _plan, _prepare, fixture
from workbench.agent.operations import OperationRegistry
from workbench.agent.orchestration_permissions import OrchestrationPermissions
from workbench.agent.permissions import rules_from_payload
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


@pytest.mark.parametrize("denied", [False, True])
def test_invalid_requirement_identifies_spec_without_redirecting_to_a_denied_refit(fixture, denied):
    from tests.test_agent_plan_criteria import requirement

    set_rules(fixture, {"deny": [{"class": "derive", "operation_id": "model.rerun"}]} if denied else {})
    fit = requirement()
    bad = requirement()
    bad["id"] = bad["operation"]["step_id"] = "second"
    bad["operation"]["spec"]["covariance"] = "clustered"
    result = _execute_tool(fixture, "update_plan", {
        "question": "Estimate both specifications", "criteria": ["Report the coefficients"],
        "steps": [{"step_id": "fit", "title": "Estimates", "operation_ids": ["model.genesis"],
                   "expected_outputs": ["Estimates"]}],
        "completion": {"source": {"run_id": fixture.run_id, "artifact_id": fixture.artifact_id},
                       "scope": "analysis", "playbooks": ["ols"], "requirements": [fit, bad]}})
    assert result.ok and not result.output["saved"]
    assert result.output["path"] == "completion.requirements[1].operation.spec"
    assert "clustered" in result.output["error"]
    assert ("changes.entity_col" in result.output["guidance"]) is not denied
    assert ("model.rerun" in str(result.output)) is not denied
    assert fixture.orchestrator.plan_store.current(SESSION) is None


def test_ask_identifies_denied_step_before_the_first_operation(fixture):
    set_rules(fixture, {"deny": [{"class": "high"}, {"class": "external"}]})
    operations = [("fit", "model.genesis"), ("effect", "postestimation.margins"), ("write", "report.compose")]
    result = plan(fixture, operations)
    assert result["saved"] and result["plan"]["status"] == "draft"
    assert not result.get("requires_confirmation")
    [blocker] = result["preflight"]["blockers"]
    assert (blocker["step_id"], blocker["operation_id"], blocker["code"]) == ("fit", "model.genesis", "PROJECT_OPERATION_DENIED")
    assert "revise" in result["guidance"].lower()
    assert not result.get("recovery")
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


def test_binary_logit_open_r1_historical_proposal_cannot_replace_prepared_exploration(fixture):
    fixture.orchestrator.execution_policy = "proposal_only"
    prepared = _prepare(fixture, _exploration_step("describe"), _exploration_step("compare"))
    assert prepared.ok and prepared.output["prepared"]
    current = prepared.output["proposal_ref"]
    plan = _plan(fixture, operations=("statistical.explore", "statistical.explore"))
    assert plan.ok and plan.output["saved"]
    assert fixture.orchestrator.plan_store.current(SESSION).steps[0].proposal_ref.to_dict() == current
    historical = {
        "proposal_id": "proposal_7285ca8a9caf41d2b09a45380486707e",
        "revision": 1, "fingerprint": "6fe0f999d44d3c354832b5dd9c2f1037a645ed568a292daebf2bf09e11f2f15e",
    }
    refused = _execute_tool(fixture, "run_operation", {"proposal_ref": historical})
    assert not refused.ok and "referenced proposal is unavailable" in refused.error_details[0]["message"]
    assert fixture.orchestrator.proposal_store.latest_status(current["proposal_id"]) == "plan_prepared"
    pending = _execute_tool(fixture, "run_operation", {"proposal_ref": current})
    assert pending.ok and pending.output["requires_confirmation"]
    assert pending.output["proposal"]["proposal_id"] == current["proposal_id"]
    assert fixture.orchestrator.operation_store.list_records() == []


def test_fit_hint_and_proposal_agree_on_composed_genesis_permission():
    policy = OrchestrationPermissions()
    policy.operation_registry = OperationRegistry()
    policy.execution_mode = "ask"
    request = {"operation_id": "operation.multi_step", "changes": {"steps": [{"operation_id": "model.genesis"}]}}
    for rules, expected in (({}, False), ({"deny": [{"class": "external"}, {"class": "high"}]}, True)):
        policy.permission_rules = rules_from_payload(rules)
        hint = policy.operation_denied(request["operation_id"], changes=request["changes"])
        denial = policy._operation_policy_denial(request, allowed_operations=())
        assert hint is expected
        assert bool(denial) is expected
