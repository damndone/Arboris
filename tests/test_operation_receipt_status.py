"""What the Agent says happened is set beside what its receipts prove.

Recorded on the v1.9.2 candidate (2026-12-24): update_plan was refused, the reply called the plan saved, and the
closing notice said the current results were saved. The reply is never rewritten or scanned; the receipts are
reported beside it.
"""
from __future__ import annotations

import json

import pytest

from tests.operation_request_fixtures import async_test
from tests.test_agent_core_restart import setup
from workbench.agent.model import ModelStreamEvent
from workbench.agent.operation_outcome import OUTCOME_NAME
from workbench.agent.operation_states import receipt_state, undone_notice
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolDefinition, ToolRegistry
from workbench.http.agent_route_projection import _messages

BUDGET = {"max_steps": 12, "timeout_s": 60}
REFUSED_PLAN = {"saved": False, "error": "completion source run_a/cleaned is not a registered dataset"}
SAVED_PLAN = {"saved": True, "plan": {"plan_id": "plan_1", "version": 1}}


def ran(status, **more):
    return {"executed": True, "operation": {"record_id": "op_1", "status": status, "error": more.pop("error", None)}, **more}


@pytest.mark.parametrize(("payload", "state"), [
    ({"ok": True, "output": {"prepared": True, "operation_ids": ["test.t_tests"]}}, "prepared"),
    ({"ok": True, "output": {"prepared": True, "preflight": {"status": "blocked"}}}, "refused"),
    ({"ok": True, "output": REFUSED_PLAN}, "not_saved"),
    ({"ok": True, "output": SAVED_PLAN}, "saved"),
    ({"ok": True, "output": {**SAVED_PLAN, "requires_confirmation": True}}, "awaiting_approval"),
    ({"ok": True, "output": {"requires_confirmation": True, "proposal": {"proposal_id": "p"}}}, "awaiting_approval"),
    ({"ok": True, "output": {"executed": False, "status": "confirmed"}}, "approved"),
    ({"ok": True, "output": ran("submitted")}, "running"),
    ({"ok": True, "output": ran("running")}, "running"),
    ({"ok": True, "output": ran("completed")}, "completed"),
    ({"ok": True, "output": ran("failed", error="singular")}, "failed"),
    ({"ok": True, "output": ran("failed", results=[{"status": "completed"}, {"status": "failed"}])}, "partial"),
    ({"ok": True, "output": {"executed": False, "error": "RuntimeError: context changed"}}, "failed"),
    ({"ok": True, "output": {"executed": False, "denied": True, "reason": "project rule"}}, "refused"),
    ({"ok": True, "output": {"executed": False, "needs_plan_step": True}}, "refused"),
    ({"ok": False, "error": "ToolVisibleError"}, "refused"),
    ({"ok": False, "error": "tool_runtime_error"}, "failed"),
    ({"ok": False, "error": "agent_timeout"}, "failed"),
    ({"ok": False, "error": "awaiting_confirmation", "output": {"executed": False, "status": "skipped"}}, None),
    ({"ok": True, "output": {"value": 3}}, None),
    ({"ok": True}, None),
])
def test_each_receipt_proves_one_state(payload, state):
    assert receipt_state(payload) == state


class Scripted:
    """Calls the given tools one request at a time, then answers with the given text."""

    def __init__(self, calls, reply):
        self.calls, self.reply, self.requests = list(calls), reply, []

    async def stream(self, request):
        self.requests.append(request)
        if self.calls:
            tool, arguments = self.calls.pop(0)
            yield ModelStreamEvent.text_delta(request.request_id, "Saved the plan and ran it. ")
            yield ModelStreamEvent.tool_call_delta(request.request_id, {
                "tool_call_id": f"call-{len(self.requests)}", "tool_id": tool, "arguments": arguments})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")
        else:
            yield ModelStreamEvent.text_delta(request.request_id, self.reply)
            yield ModelStreamEvent.done(request.request_id)


EFFECTS = {"update_plan": "proposal", "run_operation": "proposal", "export_analysis_script": "proposal",
           "save_report_version": "report_version", "inspect": "none"}


def registry(outputs):
    outputs, tools = list(outputs), ToolRegistry()

    def answer(arguments, context):
        result = outputs.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    for tool_id, effect in EFFECTS.items():
        tools.register(ToolDefinition(tool_id=tool_id, version="v1", input_schema={"type": "object"}, side_effect=effect,
                                      scope_requirements=("chain",), handler=answer, description=tool_id))
    return tools


def multi_step(*operations, **more):
    return {"operation_id": "operation.multi_step", "changes": {"steps": [{"operation_id": item} for item in operations]}, **more}


async def converse(tmp_path, steps, reply="The plan is saved and the operation ran successfully.", *, budget=BUDGET):
    adapter = Scripted([(tool, arguments) for tool, arguments, _ in steps], reply)
    core, store, repository = setup(tmp_path, adapter, runtime=registry(output for *_, output in steps))
    await core.prompt("Save a plan and run it.", budget=budget)
    return core, adapter, repository


def replies(repository):
    return [message for message in _messages(repository, "session-a")
            if message["role"] == "assistant" and message["stop_reason"] != "tool_calls"]


@pytest.mark.parametrize(("tool", "arguments", "output", "title", "state", "reason"), [
    ("update_plan", {}, REFUSED_PLAN, "Plan", "not_saved", REFUSED_PLAN["error"]),
    ("run_operation", {"operation_id": "model.rerun"}, {"executed": False, "error": "singular design"},
     "Rerun with changes", "failed", "singular design"),
    ("run_operation", multi_step("test.t_tests"), {"executed": False, "denied": True, "reason": "a project rule"},
     "t-test", "refused", "a project rule"),
    ("export_analysis_script", {}, ran("failed", error="source changed"), "Export analysis script", "failed", "source changed"),
    ("save_report_version", {}, ValueError("internal"), "Report version", "refused", None),
])
@async_test
async def test_a_claimed_success_stands_beside_the_receipt_that_refused_it(
        tmp_path, tool, arguments, output, title, state, reason):
    claim = "Done: it is saved and it ran successfully."
    core, adapter, repository = await converse(tmp_path, [(tool, arguments, output)], claim)
    [reply] = replies(repository)
    assert reply["content"] == claim
    [undone] = reply["undone_operations"]
    assert undone["state"] == state and title.casefold() in undone["title"].casefold()
    assert undone["reason"] == reason if reason else undone["reason"]
    assert len(adapter.requests) == 2
    ends = [event for event in core.events.replay("session-a") if event.event_type == "tool_execution_end"]
    assert [(event.payload["ok"], event.payload["state"]) for event in ends] == [(False, state)]
    reopened = JsonlSessionRepository(tmp_path / "workbench")
    assert replies(reopened) == replies(repository)


@pytest.mark.parametrize(("steps", "expected"), [
    ([("update_plan", {}, REFUSED_PLAN), ("update_plan", {}, SAVED_PLAN)], []),
    ([("update_plan", {}, SAVED_PLAN), ("update_plan", {}, REFUSED_PLAN)], [("Plan", "not_saved")]),
    ([("run_operation", multi_step("test.t_tests"), {"executed": False, "error": "x"}),
      ("run_operation", multi_step("test.t_tests"), ran("completed"))], []),
    ([("run_operation", multi_step("test.t_tests"), {"executed": False, "error": "x"}),
      ("run_operation", multi_step("statistical.explore"), ran("completed"))], [("t-test", "failed")]),
    ([("run_operation", multi_step("test.t_tests", prepare_only=True), {"prepared": True, "operation_ids": ["test.t_tests"]})],
     [("t-test", "prepared")]),
    ([("run_operation", multi_step("test.t_tests", prepare_only=True), {"prepared": True, "operation_ids": ["test.t_tests"]}),
      ("update_plan", {}, SAVED_PLAN)], []),
    ([("run_operation", multi_step("test.t_tests", prepare_only=True), {"prepared": True, "operation_ids": ["test.t_tests"]}),
      ("run_operation", {"plan_step_id": "a"}, ran("completed"))], []),
    ([("inspect", {}, {"operation": {"status": "failed"}})], []),
    ([("run_operation", multi_step("test.t_tests"), ran("completed"))], []),
])
@async_test
async def test_only_the_latest_receipt_of_each_request_counts(tmp_path, steps, expected):
    _core, _adapter, repository = await converse(tmp_path, steps)
    listed = replies(repository)[-1].get("undone_operations", [])
    assert [item["state"] for item in listed] == [state for _, state in expected]
    assert all(title.casefold() in item["title"].casefold() for item, (title, _) in zip(listed, expected))


def fit(*families, **more):
    return {"operation_id": "operation.multi_step", **more, "changes": {"steps": [
        {"step_id": f"s{i}", "operation_id": f"model.{family}", "spec": {"outcome": "y", "predictors": ["x"]}}
        for i, family in enumerate(families)]}}


def broken(request, *, whole=False):
    text = json.dumps(request["changes"])[:-2] + "}]"
    return json.dumps({**request, "changes": text})[:-1] if whole else {**request, "changes": text}


COMPILED = {"operation_id": "operation.multi_step", "changes": {"steps": [
    {"operation_id": "model.genesis", "spec": {"model_family": "ols", "branches": []}}]}}
WAITING = {"requires_confirmation": True, "proposal": {"proposal_id": "p"}}
PREPARED = {"prepared": True, "operation_ids": ["model.genesis"]}
UNREADABLE = ValueError("changes: broken JSON")


@pytest.mark.parametrize(("first", "output", "second"), [
    (broken(fit("ols")), UNREADABLE, fit("ols")),
    (broken(fit("ols"), whole=True), WAITING, fit("ols")),
    (broken(multi_step("test.t_tests")), UNREADABLE, multi_step("test.t_tests")),
    ({**fit("ols"), "changes": json.dumps(fit("ols")["changes"])}, UNREADABLE, fit("ols")),
    ({**fit("ols"), "changes": {"steps": json.dumps(fit("ols")["changes"]["steps"])}}, UNREADABLE, fit("ols")),
    ({**fit("ols"), "changes": "OLS of y on x"}, UNREADABLE, fit("ols")),
    (fit("ols"), UNREADABLE, COMPILED),
    (fit("ols"), UNREADABLE, {"operation_id": "operation.multi_step", "request_ref": "opreq:a:0"}),
    (fit("ols", prepare_only=True), PREPARED, fit("ols")),
    (fit("ols", "logit", prepare_only=True), PREPARED, fit("logit", "ols")),
])
@async_test
async def test_a_request_sent_again_in_another_form_is_not_listed_as_undone(tmp_path, first, output, second):
    _core, _adapter, repository = await converse(tmp_path, [("run_operation", first, output), ("run_operation", second, WAITING)])
    assert "undone_operations" not in replies(repository)[-1]


@pytest.mark.parametrize(("first", "output", "second", "state"), [
    (broken(fit("logit")), UNREADABLE, fit("ols"), "refused"),
    (fit("logit"), UNREADABLE, COMPILED, "refused"),
    (fit("ols", "logit"), UNREADABLE, fit("ols"), "refused"),
    (broken(multi_step("test.t_tests")), UNREADABLE, fit("ols"), "refused"),
    (fit("logit", prepare_only=True), PREPARED, fit("ols"), "prepared"),
])
@async_test
async def test_a_different_request_does_not_make_up_for_the_one_refused(tmp_path, first, output, second, state):
    _core, _adapter, repository = await converse(tmp_path, [("run_operation", first, output), ("run_operation", second, WAITING)])
    [undone] = replies(repository)[-1]["undone_operations"]
    assert undone["state"] == state


@async_test
async def test_the_correction_keeps_the_first_refusal_on_record_and_runs_nothing_twice(tmp_path):
    core, adapter, repository = await converse(tmp_path, [("update_plan", {}, REFUSED_PLAN), ("update_plan", {"a": 1}, SAVED_PLAN)])
    receipts = [json.loads(entry.payload["content"]) for entry in repository.get_branch("session-a")
                if entry.entry_type == "message" and entry.payload["role"] == "tool"]
    assert [receipt["output"]["saved"] for receipt in receipts] == [False, True]
    assert receipts[0]["output"]["error"] == REFUSED_PLAN["error"]
    adapter.reply = "Nothing more to do."
    await core.prompt("Is it saved?", budget=BUDGET)
    assert len(adapter.requests) == 4
    assert all("undone_operations" not in reply for reply in replies(repository))


@async_test
async def test_an_earlier_reply_keeps_its_own_note_and_the_next_reply_does_not_repeat_it(tmp_path):
    core, adapter, repository = await converse(tmp_path, [("update_plan", {}, REFUSED_PLAN)])
    await core.prompt("Thanks.", budget=BUDGET)
    first, second = replies(repository)
    assert first["undone_operations"][0]["state"] == "not_saved" and "undone_operations" not in second


@pytest.mark.parametrize(("status", "expected"), [("failed", ["failed"]), ("completed", [])])
@async_test
async def test_an_approved_operation_that_failed_between_turns_is_reported_with_the_next_reply(tmp_path, status, expected):
    core, _adapter, repository = await converse(tmp_path, [], "Approve it to continue.")
    repository.append("session-a", "custom_message", {
        "message_type": "agent_operation_result", "audience": "model", "name": OUTCOME_NAME, "content": status,
        "metadata": {"operation_record_id": "op_1", "operation_id": "model.rerun", "status": status, "error": "singular"}})
    await core.prompt("Continue.", budget=BUDGET)
    assert [item["state"] for item in replies(repository)[-1].get("undone_operations", [])] == expected


@pytest.mark.parametrize("error", ["max_steps_exceeded", "agent_timeout", "provider_request_budget"])
@async_test
async def test_a_stopped_turn_names_what_did_not_happen_and_claims_no_save(tmp_path, error):
    core, adapter, repository = await converse(tmp_path, [], "Ready.")
    core._active_command_id = "stopped"
    repository.append("session-a", "message", {"role": "tool", "name": "update_plan", "tool_call_id": "c", "command_id": "stopped",
                                               "content": json.dumps({"ok": True, "output": REFUSED_PLAN})})
    budget = {"required_s": 300.0, "remaining_s": 200.0, "timeout_s": 600, "configured_wait_s": 300.0}
    text = core._persist_terminal_error(error, request_budget=budget if error == "provider_request_budget" else None)
    assert "Plan: not saved. Reason: " + REFUSED_PLAN["error"] in text
    assert "results are saved" not in text
    assert len(adapter.requests) == 1


def test_a_reason_the_notice_already_states_is_not_repeated():
    item = {"title": "Plan", "state": "not_saved", "reason": "no dataset"}
    assert undone_notice([item], "zh") == "以下操作没有完成：\n- Plan：未保存。原因：no dataset"
    assert undone_notice([item], "en", stated="no  dataset") == "These operations did not happen:\n- Plan: not saved"
    assert undone_notice([], "en") == ""


def test_a_saved_receipt_names_the_plan_that_is_on_disk(tmp_path):
    from tests.test_agent_completion_source_node import _plan
    from tests.test_read_only_analysis import _Fixture

    runtime = _Fixture(tmp_path / "project")
    refused = _plan(runtime, "stage:missing")
    assert receipt_state(refused.to_payload()) == "not_saved" and runtime.orchestrator.plan_store.current("chain-session") is None
    assert not {"plan", "requires_confirmation"} & refused.output.keys()
    saved = _plan(runtime, "stage:source")
    plan = runtime.orchestrator.plan_store.current("chain-session")
    assert receipt_state(saved.to_payload()) == "saved" and runtime.orchestrator.plan_store.current("main-session") is None
    assert (saved.output["plan"]["plan_id"], saved.output["plan"]["version"]) == (plan.plan_id, plan.version)


def test_a_failed_operation_states_its_whole_cause_in_words():
    """Live acceptance B1 (2026-12-25): the reply's notice showed a Python dictionary cut in the middle of a word."""
    from workbench.agent.recovery import failure_reason

    cause = ("workflow did not complete; failed steps: fit: OLS_HC3_UNDEFINED: HC3 standard errors do not exist for this model, "
             "because 1 observation(s) fit themselves exactly (leverage 1): data row 7. This happens when one observation alone "
             "determines a coefficient, such as a category with a single row. Merge that category, or choose covariance robust (HC1)")
    assert failure_reason({"ok": True, "output": {"operation": {"status": "failed", "error": {"message": cause}}}}) == cause
    assert failure_reason({"output": {"operation": {"error": "plain words"}}}) == "plain words"
    assert failure_reason({"output": {"operation": {"error": {"code": "no_message"}}}}) == "{'code': 'no_message'}"
    assert len(failure_reason({"error": "x" * 5000})) == 600
