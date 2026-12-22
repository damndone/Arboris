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


@pytest.mark.parametrize("omit", [(), ("options",), ("input_mode", "options")])
def test_user_can_adopt_completed_comparison_after_its_meaning_is_confirmed(tmp_path, omit):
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
    for field in omit:
        fixed["spec"].pop(field)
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


@pytest.mark.parametrize("damage", ["columns", "request", "operation", "result", "step", "input", "digest", "fingerprint"])
def test_changed_persisted_result_columns_cannot_certify_the_frozen_request(research, damage):
    from workbench.services.research_history import collect_post_estimation_results
    from workbench.contracts.common.errors import WorkflowExecutionError
    import json
    from workbench.research_contracts import workflow_fingerprint
    from workbench.artifacts import artifact_index_transaction, sha256_file, write_json

    runtime, _ = research
    assert execute(runtime, _explore("counts", "region"))["executed"]
    test = execute(runtime, _t_test("group_test"))
    artifact = test["results"][0]["artifacts"][0]["artifact_id"]
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "requirements_met"
    run = runtime.project_root / "runs" / runtime.run_id
    assert any(row["artifact_id"] == artifact for row in collect_post_estimation_results(runtime.project_root, runtime.run_id))
    with artifact_index_transaction(run) as index:
        entry, = (item for item in index["artifacts"] if item["artifact_id"] == artifact)
        path = run / entry["path"]
        payload = json.loads(path.read_text())
        if damage == "columns":
            payload["result"]["source_columns"] = ["hours", "shift"]
            payload["result_sha256"] = workflow_fingerprint(payload["result"]).removeprefix("sha256:")
        elif damage == "request":
            payload["request"]["options"]["alpha"] = .001
        elif damage == "operation":
            payload["request"]["operation_id"] = "test.correlations"
            payload["request_fingerprint"] = workflow_fingerprint(payload["request"])
        elif damage == "result":
            payload["result"]["result"]["results"][0]["statistic"] = 37
        elif damage == "step":
            entry["step"] = "test.correlations"
        elif damage == "digest":
            payload["source"]["sha256"] = "e" * 64
        elif damage == "input":
            payload["source"]["artifact_id"] = "other"
        else:
            payload["request_fingerprint"] = "sha256:" + "0" * 64
        write_json(path, payload)
        entry["sha256"] = sha256_file(path)
    assert call(runtime, "inspect_analysis_completion", {})["status"] == "partial"
    with pytest.raises(WorkflowExecutionError):
        collect_post_estimation_results(runtime.project_root, runtime.run_id)


@pytest.mark.parametrize("kind,retired", [("human_plan_edit", True), ("user_message", False)])
def test_only_a_persons_revision_after_approval_retires_the_approved_obligations(tmp_path, kind, retired):
    from types import SimpleNamespace

    from workbench.agent.question_plan_obligations import verify_steps
    plan = SimpleNamespace(plan_id="plan-a", status="needs_approval", approved_version=2,
                           task_requirements={"latest_request": {"kind": kind, "plan_id": "plan-a", "plan_version": 3}})
    missing, _, _ = verify_steps(tmp_path, plan, None, {})
    assert (missing == []) is retired
    if not retired:
        assert missing[0]["reason"] == "approved_plan_snapshot_unavailable"


@pytest.mark.parametrize("change", [None, "actor", "snapshot_id", "duplicate", "malformed"])
def test_one_verified_human_approval_drives_both_checks(research, monkeypatch, change):
    from workbench import analysis_ledger
    from workbench.agent import plan_criteria
    from workbench.agent.completion import _Products

    runtime, _ = research
    plan = runtime.orchestrator.plan_store.current(SESSION)
    root = runtime.project_root
    rows = analysis_ledger.read(root)
    approval, = [r for r in rows if r.get("event_type") == "criteria_fixed"]
    if change == "actor":
        approval["authorized_by"] = "agent"
    elif change == "snapshot_id":
        approval["plan_snapshot"]["plan_id"] = "another"
    elif change == "duplicate":
        rows.append(dict(approval, actor="agent"))
    elif change == "malformed":
        approval["plan_snapshot"] = {}
    observed = []

    def read(project):
        observed.append(project)
        return rows

    monkeypatch.setattr(analysis_ledger, "read", read)
    checked = plan_criteria.verify(root, plan, _Products(root))
    gaps = checked["missing_plan_steps"]
    if change:
        assert gaps[0]["reason"] == "approved_plan_snapshot_unavailable"
    else:
        assert {item["step_id"] for item in gaps} == {"counts", "group_test"}
    assert observed == [root], "Check step obligations and criteria against one ledger snapshot"
