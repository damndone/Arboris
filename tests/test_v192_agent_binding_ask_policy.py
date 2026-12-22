"""Plan scope, group exploration and approval for research bindings."""

import asyncio
import json

import pandas as pd
import pytest

from tests.test_agent_plan_preflight import (
    SESSION,
    _arguments,
    _execute_tool,
    _exploration_step,
    _plan,
    _prepare,
    _test_step,
    fixture,
)
from tests.test_data_column_cast import _source_project
from tests.test_workflow_runtime import _compile
from workbench.agent.operations import OperationRegistry
from workbench.agent.orchestration_permissions import OrchestrationPermissions
from workbench.agent.permission_config import project_permission_rules
from workbench.agent.permissions import rules_from_payload
from workbench.agent.workflow_runtime import build_workflow_step_executor
from workbench.contracts.common.errors import OperationValidationError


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
    assert "clustered" in result.output["error"] and "model_options.cluster" in result.output["error"]
    assert "model.rerun" not in str(result.output), "A new clustered fit names its cluster column; no refit route"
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


def _steps(group_by):
    return [{"step_id": "inventory", "operation_id": "statistical.explore",
             "spec": {"operation": "summarize", "selected_columns": ["stock"],
                      "options": {"group_by": group_by}}}]


@pytest.mark.parametrize("bad_key", [["region", "quarter"], [], 2])
def test_explore_refuses_group_shape_before_source_lookup(bad_key):
    frame = pd.DataFrame(columns=["region", "quarter", "stock"])
    with pytest.raises(OperationValidationError) as refused:
        _compile(("source", "sheet"), frame, workflow_id="inventory", steps=_steps(bad_key))
    message = str(refused.value)
    assert "statistical.explore spec.options.group_by" in message
    assert "one column name" in message and "data.aggregate" in message
    assert "missing column" not in message


def test_single_group_resolves_and_executes_and_a_missing_key_is_named(tmp_path):
    frame = pd.DataFrame({"region": ["west", "west", "east"], "stock": [6, 8, 10]})
    project, run, artifact = _source_project(tmp_path, frame)
    draft = _compile((run, artifact), frame, workflow_id="inventory", steps=_steps("region"))
    result = build_workflow_step_executor(project, draft)(draft.steps[0], {}).payload["result"]
    assert result["group_by"] == "region"
    assert {g["value"]: g["filtered_row_count"] for g in result["groups"]} == {"east": 1, "west": 2}

    with pytest.raises(OperationValidationError, match=r"missing column\(s\): district"):
        _compile((run, artifact), frame, workflow_id="inventory", steps=_steps("district"))


def update(fixture, steps):
    result = _execute_tool(fixture, "update_plan", {"question": "Compare the groups", "steps": steps})
    assert result.ok and result.output["saved"], result
    return result.output


def step(name, operation, **fields):
    return {"step_id": name, "title": name, "operation_ids": [operation], **fields}


def test_following_preparation_guidance_on_an_existing_ask_plan_opens_the_original_card(fixture):
    from workbench.agent.model import ModelStreamEvent

    fixture.orchestrator.execution_policy = "proposal_only"
    first = step("describe", "statistical.explore")
    update(fixture, [first])
    prepared = _prepare(fixture, _test_step(["a", "b"]))
    assert prepared.ok and "plan_step_id" not in prepared.output
    requests = []
    calls = [
        ("update_plan", {"steps": [first, step("compare", "test.proportions")]}),
        ("run_operation", {"plan_step_id": "compare"}),
        ("run_operation", _arguments(fixture, [_test_step(["a", "b"])])),
    ]

    class ExtendThenRun:
        async def stream(self, request):
            tool, arguments = calls[len(requests)]
            requests.append(tool)
            yield ModelStreamEvent.tool_call_delta(request.request_id, {
                "tool_call_id": f"call-{len(requests)}", "tool_id": tool, "arguments": arguments})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    _, agent = fixture.orchestrator._chain("chain-a")
    agent.adapter = ExtendThenRun()
    asyncio.run(agent.prompt("Add the prepared comparison to the plan and run that step.",
                             budget={"max_steps": 4, "timeout_s": 30}))
    assert requests == ["update_plan", "run_operation"]
    assert agent._ready_proposal["proposal_id"] == prepared.output["proposal_ref"]["proposal_id"]
    cards = [e for e in fixture.repository.get_branch(SESSION) if e.payload.get("message_type") == "operation_proposal"]
    assert len(cards) == 1 and cards[0].payload["proposal"]["proposal_id"] == agent._ready_proposal["proposal_id"]
    assert fixture.orchestrator.operation_store.list_records() == []


@pytest.mark.parametrize("variation", ["explicit_null", "two_steps", "two_preparations"])
def test_plan_extension_preserves_explicit_unbinding_and_ambiguous_preparations(fixture, variation):
    first = step("describe", "statistical.explore")
    update(fixture, [first])
    assert _prepare(fixture, _test_step(["a", "b"])).ok
    more = [step("compare", "test.proportions")]
    if variation == "explicit_null":
        more[0]["proposal_ref"] = None
    elif variation == "two_steps":
        more.append(step("alternative", "test.proportions"))
    else:
        assert _prepare(fixture, _test_step(["b", "a"])).ok
    update(fixture, [first, *more])
    assert all(s.proposal_ref is None for s in fixture.orchestrator.plan_store.current(SESSION).steps)
    assert not _execute_tool(fixture, "run_operation", {"plan_step_id": "compare"}).ok
    assert fixture.orchestrator.operation_store.list_records() == []


def test_new_auto_binding_reopens_approval_before_execution(fixture):
    from fastapi.testclient import TestClient
    from tests.test_agent_plan_preflight import PLAN
    from workbench.app import app

    fixture.orchestrator.execution_mode = "auto"
    first = step("describe", "statistical.explore")
    original = update(fixture, [first])
    with TestClient(app) as client:
        approved = client.post(PLAN + "/approve", params={"project_root": str(fixture.project_root)},
                               json={"version": original["plan"]["version"]})
        assert approved.status_code == 200, approved.text
    prepared = _prepare(fixture, _test_step(["a", "b"]))
    assert prepared.ok
    revision = update(fixture, [first, step("compare", "test.proportions")])
    assert revision["requires_confirmation"] and revision["plan"]["status"] == "needs_approval"
    assert fixture.orchestrator.plan_store.current(SESSION).steps[1].proposal_ref.to_dict() == prepared.output["proposal_ref"]
    blocked = _execute_tool(fixture, "run_operation", {"plan_step_id": "compare"})
    assert blocked.ok and blocked.output["plan_required"]
    assert fixture.orchestrator.operation_store.list_records() == []


def test_new_step_cannot_take_a_preparation_released_from_an_earlier_step(fixture):
    assert _prepare(fixture, _test_step(["a", "b"])).ok
    first = step("original", "test.proportions")
    update(fixture, [first])
    assert fixture.orchestrator.plan_store.current(SESSION).steps[0].proposal_ref is not None
    update(fixture, [step("replacement", "test.proportions")])
    assert fixture.orchestrator.plan_store.current(SESSION).steps[0].proposal_ref is None
    assert fixture.orchestrator.operation_store.list_records() == []


def test_plan_extension_uses_the_existing_completion_source(fixture):
    from tests.test_agent_completion_reference_boundaries import artifact

    other, sha = artifact(fixture.project_root, "other", "cleaned_dataset", "processed_data", {"rows": 4})
    first = step("describe", "statistical.explore")
    plan = _execute_tool(fixture, "update_plan", {
        "question": "Compare the groups", "steps": [first],
        "completion": {"scope": "question", "playbooks": [], "source": {**other, "sha256": sha}}})
    assert plan.ok and plan.output["saved"]
    assert _prepare(fixture, _test_step(["a", "b"])).ok
    update(fixture, [first, step("compare", "test.proportions")])
    assert fixture.orchestrator.plan_store.current(SESSION).steps[1].proposal_ref is None
    assert fixture.orchestrator.operation_store.list_records() == []


def test_an_old_unbound_preparation_is_not_revived_after_a_plan_revision(fixture):
    first = step("describe", "statistical.explore")
    update(fixture, [first])
    assert _prepare(fixture, _test_step(["a", "b"])).ok
    revised = _execute_tool(fixture, "update_plan", {"criteria": ["Report counts only."]})
    assert revised.ok and revised.output["saved"]
    update(fixture, [first, step("compare", "test.proportions")])
    assert fixture.orchestrator.plan_store.current(SESSION).steps[1].proposal_ref is None
