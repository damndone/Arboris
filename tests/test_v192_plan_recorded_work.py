"""A plan written down after the work counts the operations on record for its steps, and nothing else."""
from dataclasses import replace

import pytest

from tests.test_read_only_analysis import _explore, _t_test
from tests.test_v192_agent_completion_plan_obligations import SESSION, approve, call, execute, runtime_for, step
from workbench.agent.plan_recorded_work import count_recorded_work
from workbench.agent.plans import PlanStep, awaits_approval

QUESTION = "Compare the wages of the two groups, and count the regions."
TEST, COUNTS = "test.t_tests", "statistical.explore"


@pytest.fixture(params=["ask", "auto"])
def worked(tmp_path, request):
    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "ask"
    runtime.repository.append(SESSION, "message", {"role": "user", "content": QUESTION})
    refs = {}
    for operation in (_t_test("first"), _explore("second", "region")):
        outcome = execute(runtime, operation)
        assert outcome["executed"]
        refs[operation["operation_id"]] = {"run_id": runtime.run_id,
                                           "artifact_id": outcome["results"][0]["artifacts"][0]["artifact_id"]}
    runtime.orchestrator.execution_mode = request.param
    return runtime, refs


def save(runtime, steps, refs=None):
    source = {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}
    saved = call(runtime, "update_plan", {"question": QUESTION, "steps": steps,
        "completion": {"scope": "question", "playbooks": [], "source": source},
        **({"completion_evidence": {"results": refs}} if refs else {})})
    assert saved["saved"], saved
    return saved, runtime.orchestrator.plan_store.current(SESSION)


def run_another_test(runtime):
    mode, runtime.orchestrator.execution_mode = runtime.orchestrator.execution_mode, "ask"
    assert execute(runtime, _t_test("other"))["executed"]
    runtime.orchestrator.execution_mode = mode


def done(step_id, operation):
    return {**step(step_id, operation, "Table"), "status": "done"}


def test_a_plan_saved_after_the_work_is_finished_and_not_waiting_for_approval(worked):
    runtime, refs = worked
    saved, plan = save(runtime, [done("wages", TEST), done("regions", COUNTS)], list(refs.values()))
    assert [(s.status, s.completed_operation_ids) for s in plan.steps] == [("done", (TEST,)), ("done", (COUNTS,))]
    assert plan.status == "draft" and plan.approved_version is None and not awaits_approval(plan)
    assert "requires_confirmation" not in saved and "stays pending" not in str(saved)


def test_finished_work_reads_done_without_its_results_being_named(worked):
    runtime, refs = worked
    saved, plan = save(runtime, [done("wages", TEST), done("regions", COUNTS)])
    assert {s.status for s in plan.steps} == {"done"} and not awaits_approval(plan) and "stays pending" not in str(saved)


def test_results_bound_in_a_later_draft_count_too(worked):
    runtime, refs = worked
    run_another_test(runtime)
    saved, plan = save(runtime, [done("wages", TEST)])
    assert plan.steps[0].status == "pending" and "stays pending" in str(saved) and awaits_approval(plan)
    _, plan = save(runtime, [done("wages", TEST)], [refs[TEST]])
    assert plan.steps[0].completed_operation_ids == (TEST,) and not awaits_approval(plan)


@pytest.mark.parametrize("steps,bound", [
    ([("wages", TEST), ("again", TEST)], [TEST, TEST]),
    ([("wages", TEST), ("again", TEST)], []),
    ([("wages", TEST), ("fit", "model.ols")], []),
    ([("fit", "model.ols")], [TEST, COUNTS]),
])
def test_a_claim_without_that_much_work_on_record_leaves_every_step_pending(worked, steps, bound):
    runtime, refs = worked
    saved, plan = save(runtime, [done(*item) for item in steps], [refs[name] for name in bound])
    assert {s.status for s in plan.steps} == {"pending"} and "stays pending" in str(saved)
    assert not any(s.completed_operation_ids for s in plan.steps) and awaits_approval(plan)


def test_a_step_that_ran_under_its_own_name_is_found_among_other_work(worked):
    runtime, refs = worked
    run_another_test(runtime)
    _, plan = save(runtime, [done("first", TEST), done("never_ran", TEST)])
    assert [s.status for s in plan.steps] == ["done", "pending"]


def test_a_named_step_needs_each_of_its_operations_on_record(worked):
    runtime, _ = worked
    steps = (PlanStep("first", "Both", (TEST, COUNTS), status="done"), PlanStep("again", "Other", (TEST,), status="done"))
    assert count_recorded_work(runtime.project_root, SESSION, steps, None) == steps


def test_work_another_step_already_counts_is_not_counted_again(worked):
    runtime, _ = worked
    steps = (PlanStep("wages", "Wages", (TEST,), status="done", completed_operation_ids=(TEST,)),
             PlanStep("again", "Again", (TEST,), status="done"))
    assert count_recorded_work(runtime.project_root, SESSION, steps, None) == steps


def test_work_on_other_data_is_not_the_plan_s_work(worked, monkeypatch):
    from workbench.services import research_history

    runtime, _ = worked
    monkeypatch.setattr(research_history, "proposal_matches_plan_source", lambda *_: False)
    steps = (PlanStep("wages", "Wages", (TEST,), status="done"), PlanStep("first", "First", (TEST,), status="done"))
    source = {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}
    for step in steps:
        assert count_recorded_work(runtime.project_root, SESSION, (step,), None, source) == (step,)
        assert count_recorded_work(runtime.project_root, SESSION, (step,), None)[0].completed_operation_ids == (TEST,)


def test_a_step_not_called_done_keeps_its_work_ahead(worked):
    runtime, refs = worked
    _, plan = save(runtime, [done("wages", TEST), step("regions", COUNTS, "Table")], list(refs.values()))
    assert [(s.status, s.completed_operation_ids) for s in plan.steps] == [("done", (TEST,)), ("pending", ())]
    assert awaits_approval(plan)


def test_an_operation_entered_twice_in_the_ledger_is_one_operation(worked, monkeypatch):
    from workbench import analysis_ledger

    runtime, refs = worked
    rows = [*analysis_ledger.read(runtime.project_root)] * 2
    monkeypatch.setattr(analysis_ledger, "read", lambda root: rows)
    steps = tuple(PlanStep(name, name, (TEST,), status="done") for name in ("wages", "again"))
    assert count_recorded_work(runtime.project_root, SESSION, steps, {"results": [refs[TEST]]}) == steps


def test_an_approved_plan_is_closed_by_its_own_receipts_alone(worked):
    runtime, refs = worked
    saved, _ = save(runtime, [step("wages", TEST, "Table")])
    approve(runtime, saved["plan"]["version"])
    _, plan = save(runtime, [done("wages", TEST)], [refs[TEST]])
    assert plan.approved_version is not None and plan.steps[0].status == "pending"
    assert plan.steps[0].completed_operation_ids == ()


@pytest.mark.parametrize("state", [{"status": "failed"}, {"error": "stopped"}])
def test_a_workflow_step_that_did_not_finish_is_not_counted(worked, monkeypatch, state):
    from workbench.agent import plan_recorded_work

    runtime, refs = worked
    validated = plan_recorded_work._validated_record

    def unfinished(root, record_id):
        record, workflow, digest = validated(root, record_id)
        return record, {**workflow, "steps": {key: {**step, **state} for key, step in workflow["steps"].items()}}, digest

    monkeypatch.setattr(plan_recorded_work, "_validated_record", unfinished)
    steps = (PlanStep("wages", "Wages", (TEST,), status="done"),)
    assert count_recorded_work(runtime.project_root, SESSION, steps, {"results": [refs[TEST]]}) == steps


def test_only_recorded_work_of_this_conversation_counts(worked):
    runtime, refs = worked
    steps = (PlanStep("wages", "Wages", (TEST,), status="done"),)
    counted = (replace(steps[0], completed_operation_ids=(TEST,)),)
    bound = {"results": [refs[TEST]]}
    assert count_recorded_work(runtime.project_root, SESSION, steps, bound) == counted
    assert count_recorded_work(runtime.project_root, "another-session", steps, bound) == steps
    assert count_recorded_work(runtime.project_root, "another-session", steps, None) == steps


def test_a_result_of_another_run_shows_no_work(worked):
    runtime, refs = worked
    run_another_test(runtime)
    steps = (PlanStep("wages", "Wages", (TEST,), status="done"),)
    assert count_recorded_work(runtime.project_root, SESSION, steps, {"results": [{**refs[TEST], "run_id": "other"}]}) == steps


@pytest.fixture
def fitted(tmp_path, monkeypatch):
    import numpy as np
    import pandas as pd

    from tests.test_agent_plan_preflight import _arguments, _execute_tool
    from tests.test_v192_agent_chain_two_period import confirm, design_fixture

    noise = np.random.default_rng(7)
    frame = pd.DataFrame({"dose": np.arange(50) % 5, "weeks": noise.integers(1, 12, 50)})
    frame["score"] = 3 + 0.4 * frame.dose + noise.normal(size=50)
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.execution_mode = "ask"
    case.repository.append(SESSION, "message", {"role": "user", "content": "Does adding weeks change the fit?"})
    refs = []
    for predictors in (["dose"], ["dose", "weeks"]):
        fit = {"step_id": "_".join(predictors), "operation_id": "model.ols", "spec": {"outcome": "score", "predictors": predictors}}
        record = confirm(case, _execute_tool(case, "run_operation", _arguments(case, [fit])))
        assert record.status == "completed", record.error
        [branch] = record.outputs["workflow_state"]["steps"][fit["step_id"]]["model_branches"]
        refs.append({"run_id": branch["run_id"], "artifact_id": branch["model_id"]})
    return case, refs


FITS = [done("without_weeks", "model.ols"), done("with_weeks", "model.ols")]


@pytest.mark.parametrize("named", [True, False])
def test_two_fits_confirmed_on_their_own_cards_finish_the_plan_saved_after_them(fitted, named):
    """Live A2 (2026-12-26, 2026-12-27): both fits had run, yet the plan read 0/2 and waited for approval."""
    case, refs = fitted
    _, plan = save(case, FITS, refs if named else None)
    assert {s.status for s in plan.steps} == {"done"} and not awaits_approval(plan)


def test_a_refused_primary_model_leaves_finished_steps_done(fitted, monkeypatch):
    """Live A2 (2026-12-27): naming both fits as primary was refused, and the plan went on asking for approval."""
    import json

    from workbench import analysis_ledger
    from workbench.repository.sessions import JsonlSessionRepository

    case, refs = fitted
    for ref in refs:
        receipt = {"ok": True, "output": {"run_id": ref["run_id"]}}
        case.repository.append(SESSION, "message", {"role": "tool", "name": "inspect_result_summary", "content": json.dumps(receipt)})
    save(case, FITS)
    metadata = JsonlSessionRepository.get_metadata
    monkeypatch.setattr(JsonlSessionRepository, "get_metadata", lambda *args: {**metadata(*args), "role": "main"})
    source = {"run_id": case.run_id, "artifact_id": case.artifact_id}
    refused = call(case, "update_plan", {"question": QUESTION, "steps": FITS,
        "completion": {"scope": "question", "playbooks": [], "source": source}, "completion_evidence": {"models": refs}})
    plan = case.orchestrator.plan_store.current(SESSION)
    assert refused["saved"] is False and "Primary chain lock" in refused["error"]
    assert "primary_chain_change_refused" in {row.get("event_type") for row in analysis_ledger.read(case.project_root)}
    assert {s.status for s in plan.steps} == {"done"} and not plan.completion_evidence and not awaits_approval(plan)


def test_two_fits_are_saved_with_the_first_as_primary_and_the_second_as_sensitivity(fitted, monkeypatch):
    """Live A2 (2026-12-28): the refusal advised this record, and then refused it as well."""
    from workbench.repository.sessions import JsonlSessionRepository

    case, refs = fitted
    metadata = JsonlSessionRepository.get_metadata
    monkeypatch.setattr(JsonlSessionRepository, "get_metadata", lambda *args: {**metadata(*args), "role": "main"})
    source = {"run_id": case.run_id, "artifact_id": case.artifact_id}
    request = {"question": QUESTION, "steps": FITS, "completion": {"scope": "question", "playbooks": [], "source": source}}
    refused = call(case, "update_plan", {**request, "completion_evidence": {"models": refs}})
    assert refused["saved"] is False and f"Keep {refs[0]['run_id']} " in refused["error"]
    saved = call(case, "update_plan", {**request, "completion_evidence": {"models": refs[:1], "sensitivity": refs[1:]}})
    plan = case.orchestrator.plan_store.current(SESSION)
    assert saved["saved"], saved
    assert {s.status for s in plan.steps} == {"done"} and not awaits_approval(plan)
