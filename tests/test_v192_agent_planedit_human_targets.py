from dataclasses import replace

from fastapi.testclient import TestClient

from workbench.app import app
from workbench.agent.delivery import delivery_check

from tests.test_agent_multi_target_completion import ATT, ATE, REGION_ATT
from tests.test_agent_task_requirements import _arguments, _call
from tests.test_read_only_analysis import _Fixture
from workbench.agent.completion import source_receipt
from workbench.agent.plans import Plan, PlanStore
from workbench.agent.task_requirements import RequirementBinder


def test_structured_human_target_revision_survives_continue_and_agent_resubmission(tmp_path):
    runtime = _Fixture(tmp_path)
    session = "chain-session"
    request = "Estimate ATE for wage."
    runtime.repository.append(session, "message", {"role": "user", "content": request})
    source = source_receipt(runtime.project_root, {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id})
    base = {"scope": "question", "source": source, "playbooks": []}
    assert _call(runtime, _arguments(runtime, question=request, completion={**base, "target": ATE}))["saved"]
    original = runtime.orchestrator.plan_store.current(session)
    revised = {**base, "targets": [ATT, REGION_ATT]}
    url = f"/agent/sessions/{session}/plan"
    params = {"project_root": str(runtime.project_root)}
    with TestClient(app) as client:
        approval = client.post(url + "/approve", params=params, json={"version": original.version})
        assert approval.status_code == 200, approval.text
        patched = client.patch(url, params=params, json={"version": original.version, "completion": revised})
        assert patched.status_code == 200, patched.text
        amended = patched.json()["plan"]
        assert amended["completion"] == revised
        assert amended["status"] == "needs_approval"
        assert amended["approved_version"] == original.version
        stale = client.patch(url, params=params, json={"version": original.version, "completion": {**base, "target": ATE}})
        assert stale.status_code == 409
        assert client.get(url, params=params).json()["plan"]["completion"] == revised
        criteria = client.patch(url, params=params, json={"version": amended["version"], "criteria": ["Review effects"], "completion": revised})
        assert criteria.status_code == 200, criteria.text
        assert criteria.json()["plan"]["task_requirements"] == amended["task_requirements"]
    runtime.repository.append(session, "message", {"role": "user", "content": "继续"})
    resubmitted = _call(runtime, {"completion": revised})
    assert resubmitted["saved"], resubmitted
    saved = PlanStore(runtime.repository.root).current(session)
    required = RequirementBinder(runtime.repository).bind(session, saved.task_requirements)
    assert required["estimands"] == ["ATT"]
    assert required["target_bindings"] == [ATT, REGION_ATT]
    assert required["target_source"] == source
    assert required["latest_request"]["kind"] == "human_plan_edit"
    assert required["latest_request"]["plan_version"] == amended["version"]
    assert not _call(runtime, {"completion": {**base, "target": ATT}})["saved"]
    broken = replace(saved, completion={**revised, "source": {**source, "artifact_id": "wrong_source"}})
    assert "target:requested_source_unbound" in delivery_check(runtime.project_root, broken)["missing"]


def test_upgrade_replays_the_human_target_edit_and_later_user_requests(tmp_path):
    from copy import deepcopy

    runtime = _Fixture(tmp_path)
    session = "chain-session"
    repo = runtime.repository
    repo.append(session, "message", {"role": "user", "content": "Estimate ATE for wage."})
    assert _call(runtime, _arguments(runtime))["saved"]
    original = runtime.orchestrator.plan_store.current(session)
    source = source_receipt(runtime.project_root, {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id})
    contract = {"scope": "question", "source": source, "playbooks": [], "targets": [ATT, REGION_ATT]}
    legacy_snapshot = original.to_dict()
    legacy_snapshot["version"] += 1
    legacy_snapshot["completion"] = contract
    legacy_snapshot["task_requirements"].pop("target_revision_format", None)
    repo.append_once(session, "plan_edit_intent", {"snapshot": legacy_snapshot, "changes": {"completion": contract}},
                     key=f"{original.plan_id}:{legacy_snapshot['version']}", stage="plan_edit_intent")
    runtime.orchestrator.plan_store.save(session, Plan.from_dict(legacy_snapshot))
    repo.append(session, "message", {"role": "user", "content": "Also estimate ATC."})
    repo.append(session, "message", {"role": "user", "content": "Continue."})
    stale = deepcopy(original.task_requirements)
    stale.pop("target_revision_format", None)
    stale["cursor"] = {"session_id": session, "entry_id": repo.get_metadata(session)["leaf_entry_id"]}
    rebound = RequirementBinder(repo).bind(session, stale)
    assert rebound["estimands"] == ["ATC", "ATT"]
    assert rebound["target_bindings"] == [ATT, REGION_ATT]
    assert rebound["target_source"] == source


def test_each_confirmed_target_needs_its_producer_receipt_from_the_selected_source(tmp_path):
    import shutil

    import numpy as np
    import pandas as pd

    from tests.test_data_column_cast import _source_project
    from workbench.agent.completion import evaluate
    from workbench.agent.workflow import WorkflowExecutor, compile_workflow
    from workbench.agent.workflow_runtime import build_workflow_step_executor

    rng = np.random.default_rng(73)
    covariate = rng.normal(size=80)
    treated = rng.integers(0, 2, size=80)
    frame = pd.DataFrame({"wage": covariate + treated + rng.normal(size=80),
                          "region": covariate - treated + rng.normal(size=80), "group": treated, "x": covariate})
    project, run, data = _source_project(tmp_path, frame)
    source = source_receipt(project, {"run_id": run, "artifact_id": data})
    shutil.copytree(project / "runs" / run, project / "runs" / "independent")
    other = source_receipt(project, {"run_id": "independent", "artifact_id": data})
    assert other["sha256"] == source["sha256"]
    target = {"run_id": run, "artifact_id": data, "node_ref": "stage:source"}
    steps = [{"step_id": column, "operation_id": "treatment_effects.estimate",
              "spec": {"input_mode": "frame", "column_bindings": {"outcome": column, "treatment": "group",
                       "covariates": ["x"]}, "options": {"estimand": "ATT"}}} for column in ("wage", "region")]
    workflow = compile_workflow(workflow_id="bound-outcomes", target=target, preconditions={"context_fingerprint": "a"},
                                steps=steps, available_columns=list(frame.columns))
    state = WorkflowExecutor(project).execute(workflow, build_workflow_step_executor(project, workflow))
    assert state.status == "completed", state.to_dict()
    refs = [{"run_id": run, "artifact_id": state.steps[step["step_id"]].artifact_ids[0]} for step in steps]
    contract = {"scope": "question", "playbooks": [], "source": source, "targets": [ATT, REGION_ATT]}
    assert evaluate(project, contract, {"results": refs[:1]}, target_source=source)["unbound_targets"] == [REGION_ATT]
    assert evaluate(project, contract, {"results": refs}, target_source=source)["status"] == "requirements_met"
    stale = evaluate(project, {**contract, "source": other}, {"results": refs}, target_source=other)
    assert stale["status"] == "partial" and stale["unbound_targets"] == [ATT, REGION_ATT]
