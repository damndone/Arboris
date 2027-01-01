"""A finished step is not itself unverified; what a plan lacks is named, and so is what it could cover."""
import pytest

from tests.test_agent_plan_preflight import SESSION, _arguments
from tests.test_read_only_analysis import _t_test
from tests.test_v192_agent_completion_plan_obligations import approve, call, execute, runtime_for, step
from workbench.agent.completion import partial_notice, verification_view

QUESTION = "Do hourly wages differ between the two shifts?"
PROMISED = ("Mean difference", "Its standard error", "Kind of standard error")


@pytest.fixture
def asked(tmp_path):
    runtime = runtime_for(tmp_path)
    runtime.repository.append(SESSION, "message", {"role": "user", "content": QUESTION})
    return runtime


def plan(runtime, planned, **completion):
    source = {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}
    return call(runtime, "update_plan", {"question": QUESTION, "steps": [planned],
        "completion": {"scope": "question", "playbooks": [], "source": source, **completion}})


def requirement(*covers):
    return {"id": "difference", "covers": list(covers), "operation": _t_test("shift_test")}


def finished(runtime, planned, **completion):
    runtime.orchestrator.execution_mode = "auto"
    approve(runtime, plan(runtime, planned, **completion)["plan"]["version"])
    assert execute(runtime, _t_test("shift_test"))["executed"]
    return call(runtime, "inspect_analysis_completion", {})


def test_the_notice_names_the_unmatched_outputs_and_not_the_step_that_ran(asked):
    checked = finished(asked, step("shift_test", "test.t_tests", *PROMISED))
    assert checked["status"] == "partial"
    line, = verification_view(checked)["unverified"]
    assert line == "shift_test ran; no result is matched to: " + ", ".join(PROMISED)
    notice = partial_notice(checked, "zh")
    assert "shift_test已运行" in notice and "、".join(PROMISED) in notice


def test_a_step_without_an_operation_is_not_said_to_have_run():
    gap = {"step_id": "memo", "title": "Memo", "operation_ids": [], "expected_outputs": [f"part {i}" for i in range(8)],
           "reason": "approved_output_definition_missing"}
    check = {"status": "partial", "missing": ["plan:step:memo"], "criteria_verification": {"missing_plan_steps": [gap]}}
    line, = verification_view(check)["unverified"]
    assert line.startswith("Memo; no result") and line.endswith("part 5 and 2 more")


def test_a_refused_requirement_can_be_corrected_from_the_refusal_and_then_verifies(asked):
    planned = step("shift_test", "test.t_tests", *PROMISED)
    refused = plan(asked, planned, requirements=[requirement({"criterion_index": 0})])
    assert refused["saved"] is False and "this plan has 0 criteria" in refused["error"]
    slots = [{"step_id": "shift_test", "output_index": i} for i in range(3)]
    assert all(f'"output_index": {i}' in refused["error"] for i in range(3))
    checked = finished(asked, planned, requirements=[requirement(*slots)])
    assert checked["status"] == "requirements_met" and verification_view(checked)["unverified"] == []


@pytest.mark.parametrize("approved", [False, True])
def test_a_prepared_fit_opens_a_card_without_a_typed_reply(asked, approved):
    asked.orchestrator.execution_mode = "ask"
    fit = {"step_id": "wage_fit", "operation_id": "model.ols", "spec": {"outcome": "wage", "predictors": ["group"]}}
    plan(asked, step("wage_fit", "model.ols", *PROMISED))
    prepared = call(asked, "run_operation", {**_arguments(asked, [fit]), "prepare_only": True})
    assert "A card asks the person" in prepared["guidance"] and "asked only for a plan" in prepared["guidance"]
    if approved:
        approve(asked, asked.orchestrator.plan_store.current(SESSION).version)
    sent = call(asked, "run_operation", {"plan_step_id": prepared["plan_step_id"]})
    assert sent["requires_confirmation"] and not sent.get("executed"), sent
