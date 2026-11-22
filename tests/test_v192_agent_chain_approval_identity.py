from copy import deepcopy

import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool, fixture
from workbench.agent.proposals import ProposalConfirmationError


@pytest.mark.parametrize("index", [0, 1])
def test_binary_playbook_confirmation_cannot_be_reused_for_an_edited_model(fixture, index):
    orchestrator = fixture.orchestrator
    args = _arguments(fixture, [])
    args["changes"] = {"playbook": {"id": "binary_response", "outcome": "event", "predictors": ["wage"]}}
    offered = _execute_tool(fixture, "run_operation", args)
    assert offered.ok and offered.output["requires_confirmation"]
    store = orchestrator.proposal_store
    first = store.latest_revision(offered.output["proposal"]["proposal_id"])
    assert [step["spec"]["model_family"] for step in first.changes["steps"][:2]] == ["logit", "probit"]
    changed = deepcopy(first.changes)
    changed["steps"][index]["spec"]["branches"][0]["predictors"] = ["instrument"]
    revised = store.revise(first.proposal_id, base_revision=first.revision, changes=changed)
    assert revised.fingerprint != first.fingerprint and revised.has_valid_fingerprint()
    for version in (first.revision, revised.revision):
        with pytest.raises(ProposalConfirmationError):
            orchestrator.confirm_proposal(revised.proposal_id, revision=version, fingerprint=first.fingerprint,
                actor_type="user", current_context_fingerprint=first.preconditions["context_fingerprint"],
                current_active_head_run_id=fixture.run_id)
    assert orchestrator.operation_store.list_records() == [] and store.latest_status(first.proposal_id) == "pending"
