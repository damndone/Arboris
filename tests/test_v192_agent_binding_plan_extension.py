"""A prepared workflow can also precede the matching step in an existing plan."""

import asyncio

import pytest

from tests.test_agent_plan_preflight import SESSION, _arguments, _execute_tool, _prepare, _test_step, fixture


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
        # Fallback recommended by the old selector refusal: send the typed request again.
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
