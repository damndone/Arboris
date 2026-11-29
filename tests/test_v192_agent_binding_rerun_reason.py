"""Reproduce the initial Ask goal turn's model.rerun rationale on a fresh run."""
import asyncio
import json

import pytest

from tests.test_agent_completion_request_refs import analysis
from tests.test_v192_agent_completion_advice import SESSION, delivered, receipt


@pytest.mark.parametrize("label", ["refit_logit", "fit_logit"])
def test_one_rerun_reason_addressed_to_the_actual_node_reaches_confirmation(analysis, label):
    case = analysis
    node_index = json.loads((case.project / "runs" / case.run_id / "node_index.json").read_text())
    node = next(key for key in node_index if key.startswith("model:"))
    delivered(case, receipt(case, "binary"))
    reason = "The delivered binary-outcome advice calls for a logit fit."
    def run(reasons):
        arguments = {"operation_id": "model.rerun", "target": {"run_id": case.run_id, "node_ref": node},
                     "preconditions": {"active_head_run_id": case.run_id}, "changes": {"model_type": "logit"},
                     "evidence_refs": [node], "expected_effect": ["Fit logit"], "risks": ["Interpret log odds"],
                     "method_choice_reasons": reasons}
        return asyncio.run(case.orchestrator.tool_registry("chain-a").execute({
            "tool_call_id": "refit", "tool_id": "run_operation", "arguments": arguments}, session_id=SESSION))

    offered = {"step_id": label, "branch_id": node, "reason": reason}
    for reasons in ([offered | {"branch_id": "another-model"}], [offered, offered]):
        rejected = run(reasons)
        assert not rejected.ok
    result = run([offered])
    assert result.ok and result.output["requires_confirmation"], result.error_details
    proposal = case.orchestrator.proposal_store.latest_revision(result.output["proposal"]["proposal_id"])
    [declaration] = [e for e in case.repository.get_branch(SESSION) if e.entry_type == "method_choice_declaration"]
    assert declaration.payload["reasons"] == [{"reason": reason}]
    assert declaration.payload["target"] == proposal.target
    assert "method_choice:" + declaration.entry_id in proposal.evidence_refs
    assert not case.orchestrator.operation_store.list_records()
