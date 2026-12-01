"""An approved focused question exposes only its own verified, persisted HTML."""
import asyncio
import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from scripts.agent_eval.runner import _confirm
from tests.test_agent_routes import _config
from workbench.agent.context_tools import InspectNodeContextRequest, NodeOperationContextProvider
from workbench.agent.model import ModelStreamEvent
from workbench.agent.runtime_adapter import headless_runtime_scope
from workbench.app import app
from workbench.cli_agent import continue_headless, run_headless
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


def test_confirmed_html_is_bound_to_the_exact_question_across_reopen(tmp_path):
    root = create_project(tmp_path, "cohort").root
    fit = run_workflow(root, [Path(__file__).parent / "fixtures/postestimation/data.csv"], mode="auto",
                       model_type="logit", y="yb", x=["x1", "x2"],
                       labels={"variable_labels": {"x1": "收入（千元）", "yb": "住房"},
                               "value_labels": {"yb": {"0": "无住房", "1": "拥有住房"}}})
    run = fit["run_id"]
    question = "请说明收入每增加 1 万元，拥有住房的概率变化多少。请保存报告。"
    context = NodeOperationContextProvider(root).inspect_node_context(InspectNodeContextRequest(
        request_id="source", owner_run_id=run, op_node_id="stage:cleaned", active_head_run_id=run))
    steps = [{"step_id": "contrast_report", "title": "Compare probabilities and save the report",
              "operation_ids": ["postestimation.discrete_change", "report.compose"]}]
    plan = {"question": question, "steps": steps, "completion": {"scope": "question", "playbooks": [],
            "source": {"run_id": run, "artifact_id": "cleaned_dataset"}}}
    operation = {"operation_id": "operation.multi_step", "target": {"run_id": run, "node_ref": "stage:cleaned"},
                 "preconditions": {k: context[k] for k in ("active_head_run_id", "owner_resolution",
                                                           "context_version", "context_fingerprint")},
                 "changes": {"playbook": {"id": "logit_change_report", "model_ref": "model:logit_1",
                                          "variable": "x1", "delta": 10}},
                 "evidence_refs": [], "expected_effect": [], "risks": []}
    scripted = iter([("update_plan", plan), ("run_operation", operation)])

    class Select:
        config = _config()

        async def stream(self, request):
            selection = next(scripted, None)
            if selection:
                name, args = selection
                yield ModelStreamEvent.tool_call_delta(request.request_id, {
                    "tool_id": name, "tool_call_id": name, "arguments": args})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "已记录结果。")
                yield ModelStreamEvent.done(request.request_id)

    params = {"project_root": str(root)}
    events = []
    with headless_runtime_scope(adapter_factory=lambda _: Select(), config=_config()), TestClient(app) as client:
        session = client.post("/agent/sessions", params=params, json={"role": "chain", "run_id": run,
            "chain_id": f"run:{run}", "focus": {"kind": "node", "id": "model:logit_1", "run_id": run, "label": "Logit"}}).json()["session_id"]
        options = {"mode": "ask", "execution_policy": "proposal_only", "on_event": events.append}
        proposed = asyncio.run(run_headless(root, question, session_id=session, **options))
        proposal, = proposed["pending_proposals"]
        assert "saved_report" not in proposed["assistant"]
        assert _confirm(client, root, session, run, proposal)["status"] == "completed"
        answer = asyncio.run(continue_headless(root, session, **options))["assistant"]
        report = answer["saved_report"]
        assert report["run_id"] == run
        downloaded = client.get(f"/runs/{run}/artifacts/{report['artifact_id']}", params=params)
        assert downloaded.status_code == 200 and b'observed-probability-changes' in downloaded.content
        assert hashlib.sha256(downloaded.content).hexdigest() == report["sha256"]
        assert any(e["event_type"] == "message_end" and e["payload"].get("saved_report") == report for e in events)
        again = asyncio.run(run_headless(root, "这个样本有缺失值吗？", session_id=session, **options))
        assert "saved_report" not in again["assistant"]
        repeated = asyncio.run(run_headless(root, question, session_id=session, **options))
        assert "saved_report" not in repeated["assistant"]
        reopened = client.get(f"/agent/sessions/{session}", params=params).json()
        assert [m["saved_report"] for m in reopened["messages"] if "saved_report" in m] == [report]
