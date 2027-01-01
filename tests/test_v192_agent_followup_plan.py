"""A question asked after an approved plan is finished gets its own draft; only identical verified work carries over."""
import pytest

from tests.test_read_only_analysis import _t_test
from tests.test_v192_agent_completion_plan_obligations import SESSION, approve, call, execute, runtime_for, step
from workbench.agent.plans import mark_covered
from workbench.repository.sessions import JsonlSessionRepository

LATER = "Now split the wages by group."


def wages(step_id, changed=False):
    declared = _t_test(step_id)
    return {**declared, "spec": {**declared["spec"], "options": {"group_column": "group"} if changed else {}}}


def say(runtime, text, command):
    return runtime.repository.append(SESSION, "message", {"role": "user", "content": text, "command_id": command})


def contract(runtime, *operations, **extra):
    return {"scope": "question", "playbooks": [], "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id},
            "requirements": [{"id": f"need_{i}", "operation": operation, "covers": [
                {"criterion_index": i}, {"step_id": operation["step_id"], "output_index": 0}]}
                             for i, operation in enumerate(operations)], **extra}


def update(runtime, question, *operations, **changes):
    return call(runtime, "update_plan", {
        "question": question, "criteria": [f"Report {item['step_id']}." for item in operations],
        "steps": [step(item["step_id"], item["operation_id"], "Table") for item in operations],
        "completion": contract(runtime, *operations), **changes})


@pytest.fixture(params=["ask", "auto"])
def finished(tmp_path, request):
    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = request.param
    say(runtime, "Test the wage difference.", "first")
    wage_test = wages("wage_test")
    approve(runtime, update(runtime, "Test the wage difference.", wage_test)["plan"]["version"])
    assert execute(runtime, wage_test)["executed"]
    store = runtime.orchestrator.plan_store
    assert store.current(SESSION).status == "completed"
    return runtime, store, wage_test


def test_the_same_request_cannot_restart_a_finished_plan(finished):
    runtime, store, _ = finished
    before = store.current(SESSION)
    for note in (None, "continue"):
        if note:
            say(runtime, note, note)
        refused = update(runtime, "Split the wages by group.", wages("wage_test", changed=True))
        assert refused["saved"] is False and "cannot be changed" in refused["error"]
        assert store.current(SESSION) == before


def test_a_later_question_gets_an_unapproved_plan_and_the_finished_one_is_kept(finished):
    runtime, store, _ = finished
    old = store.current(SESSION)
    asked = say(runtime, LATER, "second")
    draft = update(runtime, LATER, wages("wage_test", changed=True))
    new = store.current(SESSION)
    assert new.plan_id != old.plan_id and new.version == old.version + 1
    assert (new.status, new.approved_version, new.completion_evidence) == ("draft", None, None)
    assert new.steps[0].status == "pending" and draft["follow_up"]["reused_steps"] == []
    assert new.task_requirements["follow_up_to"] == {"plan_id": old.plan_id, "version": old.version}
    assert new.task_requirements["latest_request"]["entry_id"] == asked.entry_id
    assert store.history(SESSION)[-2] == old


def test_a_follow_up_runs_only_after_its_own_approval(finished):
    runtime, store, _ = finished
    say(runtime, LATER, "second")
    other = wages("wage_test", changed=True)
    version = update(runtime, LATER, other)["plan"]["version"]
    if runtime.orchestrator.execution_mode == "auto":
        assert not execute(runtime, other).get("executed")
    approve(runtime, version)
    assert execute(runtime, other)["executed"]
    assert store.current(SESSION).status == "completed"
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"


def test_only_the_identical_finished_step_is_reused(finished):
    runtime, store, wage_test = finished
    say(runtime, "Keep the test and add another.", "second")
    test = wages("second", changed=True)
    draft = update(runtime, "Keep the test and add another.", wage_test, test)
    assert draft["follow_up"]["reused_steps"] == ["wage_test"] and draft["follow_up"]["steps_to_run"] == ["second"]
    approve(runtime, draft["plan"]["version"])
    partial = call(runtime, "inspect_analysis_completion", {})
    assert [item["step_id"] for item in partial["criteria_verification"]["missing_plan_steps"]] == ["second"]
    assert execute(runtime, test)["executed"]
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"
    assert store.current(SESSION).status == "completed"


def test_a_step_that_reads_changed_work_is_not_reused(finished):
    runtime, store, wage_test = finished
    say(runtime, LATER, "second")
    steps = [step("first", "test.t_tests", "Table"),
             {**step("wage_test", "test.t_tests", "Table"), "depends_on": ["first"]}]
    draft = update(runtime, LATER, wages("first", changed=True), wage_test, steps=steps)
    assert draft["follow_up"]["reused_steps"] == []
    assert [item.status for item in store.current(SESSION).steps] == ["pending", "pending"]


def test_damaged_results_are_not_reused(finished):
    runtime, store, wage_test = finished
    ref, = call(runtime, "inspect_analysis_completion", {})["criteria_verification"]["requirements"][0]["verified_artifacts"]
    path = next((runtime.project_root / "runs" / ref["run_id"]).rglob(f"*{ref['artifact_id'].split(':')[-1]}*.json"))
    path.write_text(path.read_text().replace("test.t_tests", "test.z_tests"))
    say(runtime, LATER, "second")
    assert update(runtime, LATER, wage_test)["follow_up"]["reused_steps"] == []


def test_a_fully_reused_follow_up_can_itself_be_followed(finished):
    runtime, store, wage_test = finished
    say(runtime, "Explain the test again.", "second")
    draft = update(runtime, "Explain the test again.", wage_test)
    assert draft["follow_up"]["steps_to_run"] == [] and store.current(SESSION).approved_version is None
    approve(runtime, draft["plan"]["version"])
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"
    second = store.current(SESSION).plan_id
    say(runtime, LATER, "third")
    assert update(runtime, LATER, wages("wage_test", changed=True))["follow_up"]["previous_plan_id"] == second


def test_agent_supplied_evidence_never_enters_a_follow_up(finished):
    runtime, store, wage_test = finished
    ref, = call(runtime, "inspect_analysis_completion", {})["criteria_verification"]["requirements"][0]["verified_artifacts"]
    say(runtime, LATER, "second")
    update(runtime, LATER, wages("wage_test", changed=True), completion_evidence={
        "results": [{key: ref[key] for key in ("run_id", "artifact_id")}]})
    assert store.current(SESSION).completion_evidence is None


def test_a_follow_up_survives_a_restart(finished):
    runtime, store, _ = finished
    say(runtime, LATER, "second")
    update(runtime, LATER, wages("wage_test", changed=True))
    saved = store.current(SESSION)
    runtime.orchestrator._task_requirement_binder = None
    del runtime.orchestrator._task_requirement_binder
    assert runtime.orchestrator._bound_plan(SESSION).task_requirements["follow_up_to"] == saved.task_requirements["follow_up_to"]
    assert JsonlSessionRepository(runtime.repository.root, create=False).get_metadata(SESSION)


def test_a_partial_update_after_a_later_question_says_how_to_start_the_new_plan(finished):
    runtime, store, _ = finished
    before = store.current(SESSION)
    say(runtime, LATER, "second")
    refused = call(runtime, "update_plan", {"completion": contract(runtime, wages("wage_test", changed=True))})
    assert refused["saved"] is False and "add question, steps" in refused["error"]
    assert store.current(SESSION) == before


def test_a_plan_finished_by_single_confirmations_can_be_followed(tmp_path):
    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "ask"
    say(runtime, "Test the wage difference.", "first")
    first = wages("wage_test")
    update(runtime, "Test the wage difference.", first)
    old = runtime.orchestrator.plan_store.update(SESSION, lambda plan: mark_covered(plan, ["test.t_tests"], "completed"))
    assert old.approved_version is None and [item.status for item in old.steps] == ["done"]
    say(runtime, LATER, "second")
    draft = update(runtime, LATER, wages("wage_test", changed=True))
    assert draft["follow_up"]["previous_plan_id"] == old.plan_id and draft["plan"]["approved_version"] is None


@pytest.mark.parametrize("spec", [
    {"operation": "summarize", "selected_columns": ["wage"], "options": {}},
    {"operation": "scatter", "plots": [{"x_column": "age", "y_column": "wage"}, {"x_column": "hours", "y_column": "wage"}]},
])
def test_a_finished_exploration_is_reused_instead_of_run_again(tmp_path, monkeypatch, spec):
    from tests import test_read_only_analysis as sample

    frame = sample._frame().assign(age=range(60), hours=[30 + i % 7 for i in range(60)])
    monkeypatch.setattr(sample, "_frame", lambda: frame)
    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "ask"
    say(runtime, "Describe wages.", "first")
    look = {"step_id": "look", "operation_id": "statistical.explore", "spec": spec}
    approve(runtime, update(runtime, "Describe wages.", look)["plan"]["version"])
    assert execute(runtime, look)["executed"]
    row, = call(runtime, "inspect_analysis_completion", {})["criteria_verification"]["requirements"]
    assert row["status"] == "verified", row
    assert len(row["verified_artifacts"]) == len(spec.get("plots", [spec]))
    say(runtime, LATER, "second")
    draft = update(runtime, LATER, look, wages("wage_test"))
    assert draft["follow_up"]["reused_steps"] == ["look"] and draft["follow_up"]["steps_to_run"] == ["wage_test"]
