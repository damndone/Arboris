"""A focused answer must deliver the concrete work the person approved."""
from functools import partial

import pytest
from fastapi.testclient import TestClient

from tests.test_agent_plan_preflight import PLAN, SESSION, _arguments, _execute_tool
from tests.test_data_column_cast import _register_source_node_identity
from workbench.http.agent_operation_routes import _run_read_only_proposal
from tests.test_read_only_analysis import _Fixture, _explore, _t_test
from workbench.app import app


def call(runtime, name, args):
    result = _execute_tool(runtime, name, args)
    assert result.ok, result
    return result.output


def runtime_for(tmp_path):
    runtime = _Fixture(tmp_path)
    _register_source_node_identity(runtime.project_root, runtime.run_id)
    runtime.orchestrator.read_only_runner = partial(_run_read_only_proposal, runtime.project_root, runtime.orchestrator)
    return runtime


def execute(runtime, scientific_step):
    return call(runtime, "run_operation", _arguments(runtime, [scientific_step]))


def step(step_id, operation, *outputs):
    return dict(step_id=step_id, title=step_id, operation_ids=[operation], expected_outputs=list(outputs))


def approve(runtime, version):
    client = TestClient(app, base_url="http://127.0.0.1")
    result = client.post(PLAN + "/approve", params={"project_root": str(runtime.project_root)}, json={"version": version})
    assert result.status_code == 200, result.text


@pytest.fixture
def research(tmp_path):
    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "auto"
    question = "按地区列出样本数，并检验两组的工资均值差。"
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    steps = [step("counts", "statistical.explore"), step("group_test", "test.t_tests", "Wage difference test table")]
    source = {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}
    requirement = {"id": "wage_test", "covers": [{"step_id": "group_test", "output_index": 0}],
                   "operation": _t_test("group_test")}
    draft = call(runtime, "update_plan", {"question": question, "steps": steps,
        "completion": {"scope": "question", "playbooks": [], "source": source, "requirements": [requirement]}})
    assert draft["saved"]
    approve(runtime, draft["plan"]["version"])
    return runtime, steps


@pytest.mark.parametrize("skip", [False, True])
def test_one_registered_result_cannot_close_two_approved_operations(research, skip):
    runtime, steps = research
    if skip:
        assert call(runtime, "update_plan", {"steps": [steps[0], {**steps[1], "status": "skipped"}]})["saved"]
    assert execute(runtime, _explore("counts", "region"))["executed"]
    incomplete = call(runtime, "inspect_analysis_completion", {})
    assert incomplete["status"] == "partial"
    missing = incomplete["criteria_verification"]["missing_plan_steps"]
    assert [(s["step_id"], s["operation_ids"], s["expected_outputs"]) for s in missing] == [
        ("group_test", ["test.t_tests"], ["Wage difference test table"])]
    assert runtime.orchestrator.plan_store.current(SESSION).status != "completed"
    assert execute(runtime, _t_test("group_test"))["executed"]
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"


def test_new_exploratory_step_is_not_a_promised_result(research):
    runtime, steps = research
    added = step("more", "statistical.explore")
    assert call(runtime, "update_plan", {"steps": [*steps, added]})["saved"]
    assert execute(runtime, _explore("counts", "region"))["executed"]
    assert execute(runtime, _t_test("group_test"))["executed"]
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"


def test_human_can_remove_a_goal_and_reuse_the_unchanged_step(research):
    from workbench.agent.plan_control import PlanControl

    runtime, steps = research
    assert execute(runtime, _explore("counts", "region"))["executed"]
    control = PlanControl(runtime.project_root, runtime.repository, SESSION)
    contract = dict(runtime.orchestrator.plan_store.current(SESSION).completion)
    contract.pop("requirements")
    plan = control.revise(1, {"steps": steps[:1], "completion": contract})["plan"]
    assert plan["status"] == "needs_approval"
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "partial"
    approve(runtime, plan["version"])
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"


def test_another_questions_earlier_operation_cannot_replace_the_pending_test(tmp_path):
    runtime = runtime_for(tmp_path)
    assert execute(runtime, _t_test("group_test"))["executed"]
    question = "Compare wages and count regions."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    steps = [step("counts", "statistical.explore"), step("group_test", "test.t_tests")]
    plan = call(runtime, "update_plan", {"question": question, "steps": steps, "completion": {
        "scope": "question", "playbooks": [], "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}}})
    approve(runtime, plan["plan"]["version"])
    assert execute(runtime, _explore("counts", "region"))["executed"]
    checked = call(runtime, "inspect_analysis_completion", {})
    assert [s["step_id"] for s in checked["criteria_verification"]["missing_plan_steps"]] == ["group_test"]


def test_observed_test_on_another_registered_source_does_not_complete_approved_step(research):
    from workbench.agent.completion import source_receipt
    from workbench.agent.plan_control import PlanControl
    from workbench.artifacts import register_artifact

    runtime, _ = research
    run = runtime.project_root / "runs" / runtime.run_id
    other = run / "other.csv"
    other.write_bytes((run / "data.csv").read_bytes())
    register_artifact(run, "other_source", other, "raw_data", "fixture", [])
    receipt = source_receipt(runtime.project_root, {"artifact_id": "other_source", "run_id": runtime.run_id})
    control = PlanControl(runtime.project_root, runtime.repository, SESSION)
    record = execute(runtime, _t_test("group_test"))
    assert record["executed"]
    ref = {"run_id": runtime.run_id, "artifact_id": record["results"][0]["artifacts"][0]["artifact_id"]}
    control.revise(1, {"completion": {"scope": "question", "playbooks": [], "source": receipt}})
    updated = call(runtime, "update_plan", {"completion_evidence": {"results": [ref]}})
    assert updated["saved"]
    approve(runtime, updated["plan"]["version"])
    result = call(runtime, "inspect_analysis_completion", {})
    assert result["status"] == "partial"
    assert {item["step_id"] for item in result["criteria_verification"]["missing_plan_steps"]} == {"counts", "group_test"}


def test_explicitly_adopted_results_survive_approval_without_rerunning(tmp_path):
    runtime = runtime_for(tmp_path)
    outcome = execute(runtime, _t_test("group_test"))
    assert outcome["executed"]
    ref = {"run_id": runtime.run_id, "artifact_id": outcome["results"][0]["artifacts"][0]["artifact_id"]}
    question = "Use the completed wage comparison."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    plan = call(runtime, "update_plan", {"question": question, "steps": [step("group_test", "test.t_tests")],
        "completion": {"scope": "question", "playbooks": [], "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}},
        "completion_evidence": {"results": [ref]}})
    approve(runtime, plan["plan"]["version"])
    previous = runtime.orchestrator.operation_store.list_records()
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"
    assert runtime.orchestrator.operation_store.list_records() == previous


def test_one_generic_result_does_not_verify_multiple_distinct_promised_products(research):
    from workbench.agent.plan_control import PlanControl

    runtime, steps = research
    steps[1]["expected_outputs"].append("An independent validation artifact")
    revision = PlanControl(runtime.project_root, runtime.repository, SESSION).revise(1, {"steps": steps})["plan"]
    approve(runtime, revision["version"])
    assert execute(runtime, _explore("counts", "region"))["executed"]
    assert execute(runtime, _t_test("group_test"))["executed"]
    records = runtime.orchestrator.operation_store.list_records()
    checked = call(runtime, "inspect_analysis_completion", {})
    assert checked["status"] == "partial"
    verification = checked["criteria_verification"]
    assert verification["requirements"][0]["status"] == "verified"
    assert verification["missing_plan_steps"][0]["reason"] == "approved_output_definition_missing"
    assert verification["unbound_slots"] == [{"step_id": "group_test", "output_index": 1}]
    assert runtime.orchestrator.operation_store.list_records() == records


def test_legacy_completed_plan_with_skipped_work_can_be_repaired(research):
    from dataclasses import replace

    runtime, steps = research
    assert execute(runtime, _explore("counts", "region"))["executed"]
    store = runtime.orchestrator.plan_store
    store.update(SESSION, lambda plan: replace(plan, status="completed",
        steps=(plan.steps[0], replace(plan.steps[1], status="skipped"))))
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "partial"
    repaired = call(runtime, "update_plan", {"steps": steps})["plan"]
    assert repaired["status"] == "needs_approval"
    approve(runtime, repaired["version"])
    assert execute(runtime, _t_test("group_test"))["executed"]
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"


@pytest.mark.parametrize("mode", ["unbound", "definition", "proposal"])
def test_a_different_comparison_does_not_answer_the_approved_question(tmp_path, monkeypatch, mode):
    import numpy as np
    from tests import test_read_only_analysis

    frame = test_read_only_analysis._frame().assign(hours=10 + np.arange(60) % 7 + 4 * (np.arange(60) % 2),
        shift=np.where(np.arange(60) % 2, "night", "day"))
    monkeypatch.setattr(test_read_only_analysis, "_frame", lambda: frame)
    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "auto"
    question = "Compare wages between the groups."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    source = {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}
    fixed = _t_test("group_test")
    planned = step("group_test", "test.t_tests", "Wage difference by group")
    contract = {"scope": "question", "playbooks": [], "source": source}
    if mode == "proposal":
        prepared = call(runtime, "run_operation", {**_arguments(runtime, [fixed]), "prepare_only": True})
        planned["proposal_ref"] = prepared["proposal_ref"]
    if mode == "definition":
        contract["requirements"] = [{"id": "wage_test", "covers": [{"step_id": "group_test", "output_index": 0}],
                                     "operation": fixed}]
    draft = call(runtime, "update_plan", {"question": question, "steps": [planned], "completion": contract})
    approve(runtime, draft["plan"]["version"])
    wrong = _t_test("group_test")
    wrong["spec"]["column_bindings"]["columns"] = ["hours", "shift"]
    result = execute(runtime, wrong)
    if result.get("requires_confirmation"):
        confirm(runtime, result["proposal"])
    else:
        assert result["executed"]
    incomplete = call(runtime, "inspect_analysis_completion", {})
    assert incomplete["status"] == "partial"
    if mode == "unbound":
        assert incomplete["criteria_verification"]["missing_plan_steps"][0]["reason"] == "approved_output_definition_missing"
    else:
        correct = (call(runtime, "run_operation", {"plan_step_id": "group_test"}) if mode == "proposal"
                   else execute(runtime, fixed))
        if correct.get("requires_confirmation"):
            confirm(runtime, correct["proposal"])
        else:
            assert correct["executed"]
        checked = call(runtime, "inspect_analysis_completion", {})
        assert checked["status"] == "requirements_met"
        if mode == "proposal":
            receipt = checked["criteria_verification"]["verified_proposal_outputs"][0]
            assert receipt["step_id"] == "group_test" and receipt["operation_id"] == "test.t_tests"
            assert receipt["artifacts"][0]["sha256"]


def confirm(runtime, proposal):
    response = TestClient(app, base_url="http://127.0.0.1").post(
        f"/agent/sessions/{SESSION}/proposals/{proposal['proposal_id']}/confirm",
        params={"project_root": str(runtime.project_root)}, json={"revision": proposal["revision"],
        "fingerprint": proposal["fingerprint"], "active_head_run_id": runtime.run_id})
    assert response.status_code == 200, response.text


def test_user_can_adopt_completed_comparison_after_its_meaning_is_confirmed(tmp_path):
    runtime = runtime_for(tmp_path)
    question = "Compare the wages between groups."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    source = {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}
    contract = {"scope": "question", "playbooks": [], "source": source}
    planned = step("group_test", "test.t_tests", "Wage difference by group")
    draft = call(runtime, "update_plan", {"question": question, "steps": [planned], "completion": contract})
    approve(runtime, draft["plan"]["version"])
    fixed = _t_test("group_test")
    result = execute(runtime, fixed)
    assert result["executed"]
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "partial"
    ref = {"run_id": runtime.run_id, "artifact_id": result["results"][0]["artifacts"][0]["artifact_id"]}
    previous = runtime.orchestrator.operation_store.list_records()
    contract["requirements"] = [{"id": "compare", "covers": [{"step_id": "group_test", "output_index": 0}],
                                 "operation": fixed}]
    changed = call(runtime, "update_plan", {"completion": contract, "completion_evidence": {"results": [ref]}})
    assert changed["plan"]["status"] == "needs_approval"
    approve(runtime, changed["plan"]["version"])
    checked = call(runtime, "inspect_analysis_completion", {})
    assert checked["status"] == "requirements_met"
    verified = checked["criteria_verification"]["requirements"][0]
    assert verified["status"] == "verified" and verified["verified_artifacts"][0]["artifact_id"] == ref["artifact_id"]
    assert runtime.orchestrator.operation_store.list_records() == previous


def test_changed_persisted_result_columns_cannot_certify_the_frozen_request(research):
    import json
    from workbench.agent.workflow_runtime_parts.postestimation import _workflow_request_fingerprint
    from workbench.artifacts import artifact_index_transaction, sha256_file, write_json

    runtime, _ = research
    assert execute(runtime, _explore("counts", "region"))["executed"]
    test = execute(runtime, _t_test("group_test"))
    artifact = test["results"][0]["artifacts"][0]["artifact_id"]
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"
    run = runtime.project_root / "runs" / runtime.run_id
    with artifact_index_transaction(run) as index:
        entry, = (item for item in index["artifacts"] if item["artifact_id"] == artifact)
        path = run / entry["path"]
        payload = json.loads(path.read_text())
        payload["result"]["source_columns"] = ["hours", "shift"]
        payload["result_sha256"] = _workflow_request_fingerprint(payload["result"]).removeprefix("sha256:")
        write_json(path, payload)
        entry["sha256"] = sha256_file(path)
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "partial"


def recovery_prompt(runtime, *, max_steps=4, mode="auto", context=None):
    import asyncio
    from workbench.agent.model import ModelStreamEvent

    _, agent = runtime.orchestrator._chain("chain-a")
    requests = []
    runtime.orchestrator.execution_mode = mode

    class Provider:
        async def stream(self, request):
            requests.append(request.request_id)
            yield ModelStreamEvent.text_delta(request.request_id, "The wage difference has not been calculated.")
            yield ModelStreamEvent.done(request.request_id)

    agent.adapter = Provider()
    question = runtime.orchestrator.plan_store.current(SESSION).question
    answer = asyncio.run(agent.prompt(question, budget={"max_steps": max_steps, "timeout_s": 30},
                                      tool_context=context))
    return answer, len(requests)


def test_auto_resumes_the_approved_wage_specification_without_a_provider_replan(research):
    runtime, _ = research
    assert execute(runtime, _explore("counts", "region"))["executed"]
    answer, calls = recovery_prompt(runtime)
    assert calls == 1
    assert "2.676" in answer and "south 23" in answer and "not been calculated" not in answer
    workflows = [item for record in runtime.orchestrator.operation_store.list_records()
                 for item in record.changes.get("steps", [])]
    assert sorted(item["step_id"] for item in workflows) == ["counts", "group_test"]
    assert next(item for item in workflows if item["step_id"] == "group_test") == _t_test("group_test")
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"


@pytest.mark.parametrize("mode,budget,context", [("ask", 4, None), ("auto", 1, None),
                                                ("auto", 4, {"allowed_operations": []})])
def test_completion_operation_respects_mode_budget_and_command_permissions(research, mode, budget, context):
    runtime, _ = research
    assert execute(runtime, _explore("counts", "region"))["executed"]
    _, calls = recovery_prompt(runtime, max_steps=budget, mode=mode, context=context)
    assert calls <= budget
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "partial"
    assert not any(item["step_id"] == "group_test" for record in runtime.orchestrator.operation_store.list_records()
                   for item in record.changes.get("steps", []))


def test_prepared_wage_test_reuses_its_original_card_when_preflight_is_deferred(research):
    runtime, _ = research
    assert execute(runtime, _explore("counts", "region"))["executed"]
    prepared = call(runtime, "run_operation", {**_arguments(runtime, [_t_test("group_test")]), "prepare_only": True})
    ref = prepared["proposal_ref"]
    for _ in range(2):
        answer, calls = recovery_prompt(runtime)
        assert calls == 1 and "提案" in answer
        assert runtime.orchestrator.proposal_store.latest_status(ref["proposal_id"]) == "pending"
        assert call(runtime, "inspect_analysis_completion", {})["status"] == "partial"
        cards = [c for c in runtime.orchestrator.proposal_store.latest_revisions_for_session(SESSION)
                 if c.changes.get("steps") == [_t_test("group_test")]]
        assert [c.proposal_id for c in cards] == [ref["proposal_id"]]


@pytest.mark.parametrize("budget,expected", [(2, ["mean"]), (3, ["mean", "median"])])
def test_recovery_advances_only_distinct_dependency_ready_receipts(tmp_path, budget, expected):
    from workbench.agent.turn_journal import TurnJournal
    from workbench.agent.turn_store import TurnStore

    runtime = runtime_for(tmp_path)
    question = "Compare wage means and medians across groups, using the predeclared Welch and rank tests."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    operations = [_t_test("mean"), {**_t_test("median"), "operation_id": "test.nonparametric"}]
    steps = [step(o["step_id"], o["operation_id"], o["step_id"] + " contrast") for o in operations]
    steps[1]["depends_on"] = ["mean"]
    requirements = [{"id": o["step_id"], "covers": [{"step_id": o["step_id"], "output_index": 0}],
                     "operation": o} for o in operations]
    draft = call(runtime, "update_plan", {"question": question, "steps": steps, "completion": {"scope": "question",
        "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}, "playbooks": [],
        "requirements": requirements}})
    approve(runtime, draft["plan"]["version"])
    _, core = runtime.orchestrator._chain("chain-a")
    core.turn_journal = TurnJournal(TurnStore(runtime.project_root), runtime.repository, session_id=SESSION, execution_mode="auto")
    answer, calls = recovery_prompt(runtime, max_steps=budget)
    assert calls == 1
    branch = runtime.repository.get_branch(SESSION)
    charges = [e.payload for e in branch if e.entry_type == "completion_operation_attempt"]
    assert [c["step_id"] for c in charges] == expected
    assert [c["step"] for c in charges] == list(range(2, budget + 1))
    records = [item for record in runtime.orchestrator.operation_store.list_records() for item in record.changes.get("steps", [])]
    assert sorted(records, key=lambda s: s["step_id"]) == operations[:len(expected)]
    final = next(e.payload for e in reversed(branch) if e.entry_type == "message" and e.payload.get("role") == "assistant")
    check = final["completion_check"]
    if budget == 3:
        assert "Mean" in answer and "Median" in answer
        contrasts = check["approved_result_contrasts"]
        assert [c["center"] for c in contrasts] == ["mean", "median"]
        assert all(c["outcome"] == "wage" and c["group"] == "group" and c["groups"] == ["a", "b"] for c in contrasts)
        assert check["status"] == "requirements_met"
    else:
        assert check["status"] == "partial" and "approved_result_contrasts" not in check
    assert "approved_result_contrasts" not in call(runtime, "inspect_analysis_completion", {})


def test_interrupted_local_publication_rechecks_the_saved_result_without_repeating_analysis(research, monkeypatch):
    import asyncio
    from workbench.agent.turn_journal import TurnJournal
    from workbench.agent.turn_store import TurnStore

    runtime, _ = research
    assert execute(runtime, _explore("counts", "region"))["executed"]
    _, core = runtime.orchestrator._chain("chain-a")
    journal = TurnJournal(TurnStore(runtime.project_root), runtime.repository, session_id=SESSION, execution_mode="auto")
    core.turn_journal = journal
    append = runtime.repository.append_once

    def interrupt(*args, **kwargs):
        if kwargs.get("stage", "").startswith("completion_operation:"):
            raise InterruptedError("interrupted before local publication")
        return append(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(runtime.repository, "append_once", interrupt)
        with pytest.raises(InterruptedError, match="before local publication"):
            recovery_prompt(runtime)
    previous = runtime.orchestrator.operation_store.list_records()
    resumed = asyncio.run(core.resume(journal.record.turn_id))
    assert "2.676" in resumed and "south 23" in resumed and "not been calculated" not in resumed
    assert previous == runtime.orchestrator.operation_store.list_records()
    assert journal.store.get(journal.record.turn_id).steps_used == 2


def test_an_operation_name_without_a_method_uses_the_existing_provider_recovery(tmp_path):
    import asyncio
    from workbench.agent.model import ModelStreamEvent

    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "auto"
    question = "Compare wages in the two groups."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    draft = call(runtime, "update_plan", {"question": question, "steps": [step("compare", "test.t_tests")],
        "completion": {"scope": "question", "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id},
                       "playbooks": []}})
    approve(runtime, draft["plan"]["version"])
    _, core = runtime.orchestrator._chain("chain-a")
    corrections = []

    class Provider:
        async def stream(self, request):
            repair = [m for m in request.messages if m.get("name") == "workbench_completion_recovery"]
            corrections.append(bool(repair))
            if len(corrections) == 2:
                assert "compare" in repair[-1]["content"]
                assert not runtime.orchestrator.operation_store.list_records()
                yield ModelStreamEvent.tool_call_delta(request.request_id, {"tool_call_id": "compare-wages",
                    "tool_id": "run_operation", "arguments": _arguments(runtime, [_t_test("compare")])})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "The comparison is ready.")
                yield ModelStreamEvent.done(request.request_id)

    core.adapter = Provider()
    asyncio.run(core.prompt(question, budget={"max_steps": 4, "timeout_s": 30}))
    assert corrections[:2] == [False, True]
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"
    assert not any(e.entry_type == "completion_operation_attempt" for e in runtime.repository.get_branch(SESSION))


@pytest.mark.parametrize("budget,mode,count,card", [(5, "auto", 2, True), (2, "auto", 1, False), (5, "ask", 0, False)])
def test_full_analysis_resumes_typed_descriptions_and_stops_at_the_first_model_card(tmp_path, budget, mode, count, card):
    runtime = runtime_for(tmp_path)
    question = "Describe regional counts and wage levels. Fit a wage model and write a full analysis."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    operations = [_explore("counts", "region"),
        {"step_id": "levels", "operation_id": "statistical.explore", "spec": {
            "operation": "summarize", "selected_columns": ["wage"], "options": {"group_by": "region"}}},
        {"step_id": "fit", "operation_id": "model.genesis", "spec": {
            "model_family": "ols", "branches": [{"branch_id": "model", "outcome": "wage", "predictors": ["group"]}]}}]
    steps = [step(o["step_id"], o["operation_id"], o["step_id"] + " output") for o in operations]
    steps[1]["depends_on"] = ["counts"]
    steps[2]["depends_on"] = ["levels"]
    requirements = [{"id": o["step_id"], "covers": [{"criterion_index": i}], "operation": o}
                    for i, o in enumerate(operations)]
    draft = call(runtime, "update_plan", {"question": question, "steps": steps, "criteria": ["Counts", "Levels", "Fit"],
        "allowed_classes": ["analyze", "derive"], "completion": {"scope": "analysis", "playbooks": ["panel"],
        "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}, "requirements": requirements}})
    approve(runtime, draft["plan"]["version"])
    answer, calls = recovery_prompt(runtime, max_steps=budget, mode=mode)
    executed = [op for record in runtime.orchestrator.operation_store.list_records() for op in record.changes.get("steps", [])]
    assert sorted(executed, key=lambda op: op["step_id"]) == operations[:count]
    assert calls == 1
    if card:
        assert "confirm to run" in answer.lower()
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "partial"
    cards = [c for c in runtime.orchestrator.proposal_store.latest_revisions_for_session(SESSION)
             if runtime.orchestrator.proposal_store.latest_status(c.proposal_id) == "pending"]
    assert [c.changes["steps"] for c in cards] == ([[operations[2]]] if card else [])
    if card:
        previous = runtime.orchestrator.operation_store.list_records()
        repeated, calls = recovery_prompt(runtime, max_steps=budget)
        assert calls == 1 and repeated == answer
        assert runtime.orchestrator.operation_store.list_records() == previous
        outstanding = [c.proposal_id for c in runtime.orchestrator.proposal_store.latest_revisions_for_session(SESSION)
                       if runtime.orchestrator.proposal_store.latest_status(c.proposal_id) == "pending"]
        assert outstanding == [cards[0].proposal_id]
