"""Ask drill binary_logit.open.r1, tool 11 (zero-based)."""

from tests.test_agent_plan_preflight import (
    SESSION, _execute_tool, _exploration_step, _plan, _prepare, fixture,
)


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
