"""Resume only the originating, approved contrast on the registered refit."""
import json
from types import SimpleNamespace

import pytest

from workbench.agent.completion_early_dictionary import first_contrast


@pytest.mark.parametrize("change", ["same", "different-question", "different-event", "missing-unit", "no-receipt"])
def test_refit_rechecks_the_question_event_and_signed_change(change):
    question = "如果剂量降低 2 毫克，缓解的概率会提高多少？"
    labels = {"dose": {"name": "dose", "variable_label": "剂量（毫克）"},
              "outcome": {"name": "outcome", "value_labels": {"0": "持续", "1": "缓解"}}}
    facts = {"source": {"run_id": "child", "node_ref": "stage:cleaned", "sha256": "a" * 64},
             "dataset": {"columns": [{"name": name} for name in labels], "columns_omitted": 0},
             "declared_labels": labels, "model": {"model_type": "logit", "node_ref": "model:logit_1",
                                                  "outcome": "outcome", "predictors": ["dose"]}}
    if change == "different-event":
        labels["outcome"]["value_labels"] = {"0": "缓解", "1": "持续"}
    if change == "missing-unit":
        labels["dose"]["variable_label"] = "剂量"
    content = json.dumps({"context": {"observations": facts}, "guidance": "Registered refit."})
    receipt = None if change == "no-receipt" else (question, content)
    core = SimpleNamespace(refit_probability_prefetch=lambda: receipt, _core_phase=None, _steps_used=0,
                           tools=[{"tool_id": name} for name in ("inspect_data_schema", "inspect_node_context")])
    current = question.replace("2", "5") if change == "different-question" else question
    result = first_contrast(core, current, after_refit=True)
    if change != "same":
        assert result is None
    else:
        packet = json.loads(result["packet"])
        assert packet["context"]["observations"]["probability_change"] == {"dose": {"outcome": {"delta": "-2"}}}
        assert "logit_change_report" in packet["guidance"]


def test_same_ask_confirms_refit_then_composes_its_contrast(tmp_path):
    import asyncio
    from pathlib import Path

    from fastapi.testclient import TestClient
    from scripts.agent_eval.runner import _confirm
    from tests.test_agent_routes import _config
    from workbench.agent.model import ModelStreamEvent, provider_request_parts
    from workbench.agent.operations import OperationRecordStore
    from workbench.agent.runtime_adapter import headless_runtime_scope
    from workbench.app import app
    from workbench.cli_agent import continue_headless, run_headless
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    root = create_project(tmp_path, "cohort").root
    fit = run_workflow(root, [Path(__file__).parent / "fixtures/postestimation/data.csv"], mode="auto",
                       model_type="ols", y="yb", x=["x1", "x2"],
                       labels={"variable_labels": {"x1": "收入（千元）", "yb": "住房"},
                               "value_labels": {"yb": {"0": "无住房", "1": "拥有住房"}}})
    head = fit["run_id"]
    requests = []

    class Select:
        config = _config()

        async def stream(self, request):
            messages, _ = provider_request_parts(request, reasoning_source=None)
            requests.append(messages)
            packet = json.loads(next(m["content"] for m in reversed(messages)
                                     if m.get("name") == "workbench_data_prefetch"))
            facts = packet["context"]["observations"]
            source, model = facts["source"], facts["model"]
            if len(requests) in {1, 3}:
                op = "model.rerun" if len(requests) == 1 else "operation.multi_step"
                node = model["node_ref"] if op == "model.rerun" else source["node_ref"]
                name, args = "inspect_operation_contract", {"operation_id": op, "owner_run_id": source["run_id"],
                                                             "active_head_run_id": head, "op_node_id": node}
            elif len(requests) in {2, 4}:
                result = json.loads(next(m["content"] for m in reversed(messages) if m["role"] == "tool"))["output"]
                pre = {k: result[k] for k in ("active_head_run_id", "owner_resolution", "context_version", "context_fingerprint")}
                if len(requests) == 2:
                    op, changes = "model.rerun", {"model_type": "logit"}
                else:
                    variable, = facts["probability_change"]
                    signed = facts["probability_change"][variable][model["outcome"]]["delta"]
                    op = "operation.multi_step"
                    changes = {"playbook": {"id": "logit_change_report", "variable": variable,
                                            "model_ref": model["node_ref"], "delta": float(signed)}}
                name, args = "run_operation", {"operation_id": op, "changes": changes, "preconditions": pre,
                    "target": {"run_id": result["owner_run_id"], "node_ref": result["op_node_id"]},
                    "evidence_refs": [], "expected_effect": [], "risks": []}
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "Stop.")
                yield ModelStreamEvent.done(request.request_id)
                return
            yield ModelStreamEvent.tool_call_delta(request.request_id, {
                "tool_id": name, "tool_call_id": f"call-{len(requests)}", "arguments": args})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    params = {"project_root": str(root)}
    with headless_runtime_scope(adapter_factory=lambda _: Select(), config=_config()), TestClient(app) as client:
        created = client.post("/agent/sessions", params=params, json={"role": "chain", "chain_id": f"run:{head}",
            "run_id": head, "focus": {"kind": "node", "id": "model:ols_1", "run_id": head, "label": "OLS"}})
        session = created.json()["session_id"]
        options = {"mode": "ask", "execution_policy": "proposal_only", "on_event": lambda _: None}
        question = "请说明收入每增加 1 万元，拥有住房的概率变化多少。"
        records = OperationRecordStore(root / "workbench")
        for i, operation in enumerate(("model.rerun", "operation.multi_step")):
            turn = asyncio.run(continue_headless(root, session, **options) if i else
                               run_headless(root, question, session_id=session, **options))
            if i:
                from workbench.agent.operation_outcome import produced_run

                receipt = next(m["content"] for m in reversed(requests[2])
                               if m.get("name") == "workbench_operation_result")
                child = produced_run(record.to_dict())
                assert child and f"It produced run {child}," in receipt
                assert f"head stays run {head}." in receipt
                assert f'model_run_id to "{child}"' in receipt and '"model:logit_1"' in receipt
                assert child != head
                packet = json.loads(next(m["content"] for m in reversed(requests[2])
                                         if m.get("name") == "workbench_data_prefetch"))
                facts = packet["context"]["observations"]
                assert facts["source"]["run_id"] == child
                assert facts["model"]["node_ref"] == "model:logit_1"
                assert facts["probability_change"] == {"x1": {"yb": {"delta": "10"}}}
                assert "logit_change_report" in packet["guidance"]
            proposal, = turn["pending_proposals"]
            assert proposal["operation_id"] == operation
            assert not any(r.proposal_id == proposal["proposal_id"] for r in records.list_records())
            confirmed = _confirm(client, root, session, head, proposal)
            assert confirmed["status"] == "completed", confirmed
            record, = [r for r in records.list_records() if r.proposal_id == proposal["proposal_id"]]
            assert record.status == "completed", record.error
    state = record.outputs["workflow_state"]["steps"]
    comparison, = state["comparison"]["artifact_ids"]
    report = next(a for a in state["report"]["artifact_ids"] if a.endswith("_html"))
    child_root = root / "runs" / child
    artifacts = {a["artifact_id"]: child_root / a["path"]
                 for a in json.loads((child_root / "artifacts_index.json").read_bytes())["artifacts"]}
    assert len(requests) == 4
    assert json.loads(artifacts[comparison].read_bytes())["result"]["model_run_id"] == child
    assert comparison in artifacts[report].read_text()
