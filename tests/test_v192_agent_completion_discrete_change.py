"""The manual workflow and Agent delivery consume the same immutable contrast."""
import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.test_agent_plan_preflight import SESSION, _execute_tool, fixture
from workbench.app import app
from workbench.orchestrator import run_workflow


@pytest.mark.parametrize("question,labels,delta,expected", [
    ("How much does the probability of yb change for a 3-unit increase in x1?", {}, 3, True),
    ("How much does the probability of `yb` change for a 3-unit increase in `x1`?", {}, 3, True),
    ("How much does the probability of yb change for a 3-unit increase in x2?", {}, 3, False),
    ("How much does the probability of yb change for a 3-unit decrease in x1?", {}, 3, False),
    ("How much does the probability of other change for a 3-unit increase in x1?", {}, 3, False),
    ("我要一张表和一段话说明收入每增加 1 万元，拥有住房的概率变化多少。请完成。",
     {"x1": "收入（千元）", "yb": "拥有住房"}, 10, True),
    ("收入每增加 1 万元，拥有住房的概率变化多少？", {"x1": "收入（美元）", "yb": "拥有住房"}, 10, False),
    ("收入每增加 1 万元，拥有住房的概率变化多少？", {"x1": "收入（千元）", "yb": "拥有住房"}, 1, False),
    ("收入每增加 1 万元，拥有住房的概率变化多少？", {}, 10, False),
])
def test_manual_discrete_change_and_agent_completion(fixture, question, labels, delta, expected):
    root = fixture.project_root
    fit = run_workflow(root, [Path(__file__).parent / "fixtures/postestimation/data.csv"],
                       mode="auto", model_type="logit", y="yb", x=["x1", "x2", "x3"],
                       labels={"variable_labels": labels})
    assert fit["status"] == "completed"
    run = fit["run_id"]
    source = {"run_id": run, "artifact_id": "cleaned_dataset"}
    step = {"step_id": "compare", "operation_id": "postestimation.discrete_change",
            "spec": {"model_ref": "model:logit_1", "variable": "x1", "delta": delta, "at": "observed_average"}}
    client = TestClient(app, base_url="http://127.0.0.1")
    params = {"project_root": str(root)}
    preview = client.post("/operations/run", params=params, json={"mode": "preview", "request_id": "paired",
        "target": {"kind": "dataset_node", "node_id": "stage:cleaned", **source}, "steps": [step]})
    assert preview.status_code == 200, preview.text
    approval = {k: preview.json()[k] for k in ("request_id", "preview_id", "fingerprint")}
    response = client.post("/operations/run", params=params, json={"mode": "confirm", **approval})
    assert response.status_code == 200 and response.json()["status"] == "completed", response.text
    ref, = response.json()["steps"][0]["artifact_refs"]
    fixture.repository.append(SESSION, "message", {"role": "user", "content": question})
    updated = _execute_tool(fixture, "update_plan", {"question": question, "steps": [
        {"step_id": "compare", "title": "Compare predicted probabilities", "operation_ids": [step["operation_id"]]}],
        "completion": {"scope": "question", "playbooks": [], "source": source},
        "completion_evidence": {"results": [{"run_id":run, "artifact_id":ref["artifact_id"]}]}})
    assert updated.ok and updated.output["saved"], updated
    result = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert result["status"] == ("requirements_met" if expected else "partial"), result
    assert ("question:requested_probability_change" in result["missing"]) == (not expected)
    if expected:
        owner = root / "runs" / run
        index_path = owner / "artifacts_index.json"
        index = json.loads(index_path.read_text())
        record, = [item for item in index["artifacts"] if item["artifact_id"] == ref["artifact_id"]]
        path = owner / record["path"]
        payload = json.loads(path.read_text())
        payload["result"]["estimate"] = 0.99
        path.write_text(json.dumps(payload))
        record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        index_path.write_text(json.dumps(index))
        changed = _execute_tool(fixture, "inspect_analysis_completion", {}).output
        assert changed["status"] == "partial" and "question:requested_probability_change" in changed["missing"]



def test_chain_proposal_uses_existing_confirmation_and_publishes_the_contrast(fixture):
    from workbench.agent.chains import ChainStore
    from workbench.agent.context_tools import InspectNodeContextRequest

    root = fixture.project_root
    fit = run_workflow(root, [Path(__file__).parent / "fixtures/postestimation/data.csv"],
                       mode="auto", model_type="logit", y="yb", x=["x1", "x2", "x3"])
    assert fit["status"] == "completed"
    run = fit["run_id"]
    ChainStore(fixture.repository.root).activate("chain-a", active_head_run_id=run)
    ctx = fixture.orchestrator.context_provider.inspect_node_context(InspectNodeContextRequest(
        request_id="contrast", owner_run_id=run, op_node_id="stage:cleaned", active_head_run_id=run))
    step = {"step_id": "compare", "operation_id": "postestimation.discrete_change",
            "spec": {"model_ref": "model:logit_1", "variable": "x1", "delta": 2}}
    result = _execute_tool(fixture, "run_operation", {"operation_id": "operation.multi_step",
        "target": {"run_id": run, "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset"},
        "preconditions": {k: ctx[k] for k in ("active_head_run_id", "context_fingerprint",
                                              "context_version", "owner_resolution")},
        "changes": {"steps": [step]}, "evidence_refs": ["model:logit_1"], "expected_effect": [], "risks": [],
        "prepare_only": True})
    assert result.ok and result.output.get("proposal_ref"), result
    reference = result.output["proposal_ref"]
    fixture.orchestrator.read_only_runner = None
    pending = _execute_tool(fixture, "run_operation", {"proposal_ref": reference})
    assert pending.ok and pending.output.get("requires_confirmation"), pending
    proposal = fixture.orchestrator.proposal_store.latest_revision(pending.output["proposal"]["proposal_id"])
    assert not fixture.orchestrator.operation_store.list_records()
    record = fixture.orchestrator.confirm_proposal(proposal.proposal_id, revision=proposal.revision,
        fingerprint=proposal.fingerprint, actor_type="user",
        current_context_fingerprint=ctx["context_fingerprint"], current_active_head_run_id=run)
    executed = asyncio.run(fixture.orchestrator.execute_confirmed_operation(record.record_id, project_root=root,
        current_context_fingerprint=ctx["context_fingerprint"], current_active_head_run_id=run))
    assert executed.status == "completed", executed.error
    saved = executed.outputs["workflow_state"]["steps"]["compare"]
    assert saved["status"] == "completed" and len(saved["artifact_ids"]) == 1
    artifact_id, = saved["artifact_ids"]
    path = root / "runs" / run / "artifacts/post_estimation" / (artifact_id + ".json")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == saved["result_fingerprint"]
    result = json.loads(path.read_text())["result"]
    assert (result["model_run_id"], result["variable"], result["delta"]) == (run, "x1", 2)


FINITE = "How much does the probability of yb change for a 3-unit increase in x1?"
MARGINS = "postestimation.margins"
CONTRAST = "postestimation.discrete_change"


@pytest.mark.parametrize("question,operations,warn", [
    (FINITE, [MARGINS], True),
    (FINITE, [MARGINS, CONTRAST], False),
    ("Estimate the average marginal effect of x1 on the probability scale.", [MARGINS], False),
    ("Describe the data.", [MARGINS], False),
])
def test_ask_draft_guidance_uses_the_persons_quantity(fixture, question, operations, warn):
    fixture.orchestrator.execution_mode = "ask"
    fixture.repository.append(SESSION, "message", {"role": "user", "content": question, "command_id": "initial"})
    saved = _execute_tool(fixture, "update_plan", {"question": "Estimate an average derivative.",
        "steps": [{"step_id": "estimate", "title": "Effects", "operation_ids": operations}]}).output
    assert saved["saved"] and saved["plan"]["steps"][0]["operation_ids"] == operations
    advice = saved.get("method_guidance")
    assert bool(advice) == warn
    if warn:
        assert advice["step_ids"] == ["estimate"] and advice["operation_id"] == CONTRAST
        assert advice["requested_changes"] == saved["plan"]["task_requirements"]["probability_changes"]
        assert "unit" in advice["message"] and "operation.multi_step" in advice["message"]
