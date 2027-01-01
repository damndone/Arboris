"""Only an already confirmed, identical successful replacement may satisfy a failed step."""
from dataclasses import replace

import pytest

from workbench.agent import plans
from workbench.repository.operation_records import OperationRecord
from workbench.repository.proposals import ProposalStore


def receipt(proposal, status, plan):
    return OperationRecord(record_id="record_" + proposal.proposal_id,
        operation_id=proposal.operation_id, operation_version=proposal.operation_version,
        proposal_id=proposal.proposal_id, proposal_revision=proposal.revision,
        proposal_fingerprint=proposal.fingerprint, agent_session_id=proposal.session_id,
        chain_id=proposal.chain_id, command_id="command", target=proposal.target, changes=proposal.changes,
        preconditions=proposal.preconditions, actor_type="user", status=status,
        execution={"confirmed_plan": plans.receipt_snapshot(plan)}, confirmation={"status": "confirmed"},
        verification={"passed": status == "completed"}, effect_status=status)


@pytest.mark.parametrize("change", ["exact", "target", "changes", "chain_id", "preconditions"])
def test_only_exact_verified_replacement_unlocks_dependent_step(tmp_path, change):
    store, proposals = plans.PlanStore(tmp_path), ProposalStore(tmp_path)
    session = "test_session"
    arguments = dict(session_id=session, chain_id="chain_a", operation_id="data.recode",
                     target={"run_id": "base"}, changes={"column": "mode"},
                     preconditions={"source_artifact_fingerprint": "a" * 64},
                     evidence_refs=[], expected_effect=[], risks=[])
    original = proposals.create(**arguments, proposal_id="original")
    ref = plans.PlanProposalRef.of(original)
    later = plans.PlanProposalRef("next", 1, "b" * 64)
    plan = plans.approve(plans.merge(None, question="Review", criteria=[], steps=(
        plans.PlanStep("first", "Recode", ("data.recode",), proposal_ref=ref),
        plans.PlanStep("second", "Check", ("test.t_tests",), ("first",), proposal_ref=later)),
        budget={"steps": 4}, allowed_classes=None))
    store.save(session, plan)
    plan = store.current(session)
    failed, _ = store.apply_receipt(session, receipt(original, "failed", plan))
    assert failed.steps[0].status == "failed"
    if change != "exact":
        arguments[change] = "other" if change == "chain_id" else {"changed": "other"}
    replacement = proposals.create(**arguments, proposal_id="new")
    assert not plans.scope_for(failed, ["data.recode"], proposal_ref=plans.PlanProposalRef.of(replacement),
                               bound_preflight_ready=True)["in_plan"]
    success = receipt(replacement, "completed", failed)
    after, updated = store.apply_receipt(session, success)
    assert (updated == ["first"]) == (change == "exact")
    assert plans.scope_for(after, ["test.t_tests"], proposal_ref=later,
                           bound_preflight_ready=True)["in_plan"] == (change == "exact")
    assert not plans.scope_for(after, ["test.t_tests"], proposal_ref=replace(later, revision=2),
                               bound_preflight_ready=True)["in_plan"]
    if change == "exact":
        assert after.steps[0].proposal_ref == plans.PlanProposalRef.of(replacement)
        assert store.apply_receipt(session, success)[1] == []
        assert any(row.steps[0].status == "failed" and row.steps[0].proposal_ref == ref for row in store.history(session))


def test_bound_plan_does_not_mislabel_a_changed_request_as_off_plan():
    ref = plans.PlanProposalRef("bound", 1, "a" * 64)
    step = plans.PlanStep("compare", "Check", ("test.t_tests",), proposal_ref=ref)
    plan = plans.approve(plans.merge(None, question="Compare", criteria=[], steps=(step,),
                                    budget={"steps": 4}, allowed_classes=None))
    assert plans.scope_for(plan, list(step.operation_ids), proposal_ref=ref, bound_preflight_ready=True)["in_plan"]
    for candidate, detail in [(replace(ref, revision=2), "revision"), (replace(ref, fingerprint="b"*64), "fingerprint")]:
        scope = plans.scope_for(plan, list(step.operation_ids), proposal_ref=candidate, bound_preflight_ready=True)
        assert not scope["in_plan"]
        assert detail in scope["mismatch_reason"]
