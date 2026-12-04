"""A later user's request can adopt exact completed work only through a fresh plan approval."""
import pytest

from tests.test_read_only_analysis import _explore
from tests.test_v192_agent_completion_plan_obligations import SESSION, approve, call, execute, runtime_for, step
from workbench.agent.completion import _Products
from workbench.agent.question_plan_obligations import verify_steps


@pytest.mark.parametrize("changed_spec", [False, True])
def test_followup_preserves_the_user_request_and_only_adopts_matching_receipts(tmp_path, changed_spec):
    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "auto"
    repo, store = runtime.repository, runtime.orchestrator.plan_store
    original = "Count observations by region."
    repo.append(SESSION, "message", {"role": "user", "content": original, "command_id": "first"})
    source = {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}
    counts = _explore("counts", "region")
    steps = [step("counts", "statistical.explore", "Count observations")]
    def contract(op):
        return {"scope": "question", "playbooks": [], "source": source,
                "requirements": [{"id": "count", "covers": [{"criterion_index": 0}], "operation": op}]}
    first = call(runtime, "update_plan", {"question": original, "steps": steps, "criteria": ["Count regions."],
                                         "completion": contract(counts)})
    approve(runtime, first["plan"]["version"])
    assert execute(runtime, counts)["executed"]
    old = store.current(SESSION)
    assert old.status == "completed"
    followup = {"question": "Compare group sizes.", "steps": steps, "criteria": ["Report the requested count."],
                "completion": contract(_explore("counts", "group") if changed_spec else counts)}
    assert call(runtime, "update_plan", followup)["saved"] is False
    assert store.current(SESSION) == old
    question = "Please use the saved result to compare the group sizes."
    repo.append(SESSION, "message", {"role": "user", "content": question, "command_id": "second"})
    draft = call(runtime, "update_plan", followup)
    assert draft["requires_confirmation"]
    new = store.current(SESSION)
    assert new.plan_id != old.plan_id and new.version > old.version and new.approved_version is None
    assert new.status == "draft" and new.question == question and old in store.history(SESSION)
    assert new.task_requirements["follow_up_to"] == {
        "plan_id": old.plan_id, "version": old.version, "session_id": SESSION,
        "request_entry_id": new.task_requirements["latest_request"]["entry_id"]}
    assert new.steps[0].status == ("pending" if changed_spec else "done")
    if changed_spec:
        assert not new.completion_evidence and not draft["follow_up"]["reused"]
    else:
        assert len(new.completion_evidence["results"]) == len(draft["follow_up"]["reused"]) == 1
        approve(runtime, new.version)
        gaps, proofs, _ = verify_steps(runtime.project_root, store.current(SESSION), _Products(runtime.project_root), {},
                                       receipts_only=True)
        assert not gaps and proofs[0]["operation_record_id"] == draft["follow_up"]["reused"][0]["record_id"]
