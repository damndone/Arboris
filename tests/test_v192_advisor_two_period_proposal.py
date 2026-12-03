"""First-turn DID advice distinguishes stated roles from locally observed support."""
import json

from tests.test_v192_advisor_design import facts
from workbench.agent.prefetch_design import project_guarded_prefetch


def test_conditional_proposal_forms_precede_local_validation_in_outbound_advice():
    data = facts(columns=["exposed", "after"], comparison_intent="two_group_two_period_did")
    data["schema"] = "workbench.initial_plan_facts.v1"
    packet = {"context": {"protocol_version": "initial-plan-facts/v1", "observations": data}}
    message = {"role": "system", "name": "workbench_data_prefetch", "content": json.dumps(packet)}
    view = json.loads(project_guarded_prefetch(message)["content"])["context"]["observations"]
    guidance = " ".join(view["design_advice"]["needs_confirmation"])
    assert "user-stated" in guidance and "one focused question" in guidance
    assert "If this request includes fit_ref" in guidance
    assert "only fit_ref and playbook" in guidance and "otherwise" in guidance
    assert "changes.playbook" in guidance
    assert "Workbench validates" in guidance and "observed codes" in guidance
    assert "Confirm continuous outcome and observed group/period codes" not in guidance
    assert "fit_ref" not in view
