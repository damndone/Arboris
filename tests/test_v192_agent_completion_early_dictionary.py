"""User-visible, first-command checks for explicit finite probability contrasts."""
import asyncio
import json

import pytest

from tests.test_v192_agent_prefetch import chain, panel_seed
from workbench.agent.model import ModelStreamEvent
from workbench.artifacts import register_artifact, write_json

QUESTION = "如果剂量降低 2 毫克，缓解的概率会提高多少？"


def setup_ask(panel_seed, monkeypatch, labels, values=None):
    _, run = panel_seed
    path = run / "diagnostic_summary.json"
    write_json(path, {"schema_version": "diagnostic_summary.v1", "run_id": run.name,
                      "labels": {"variable_labels": labels, "value_labels": values or {}}})
    register_artifact(run, "diagnostic_summary", path, "metadata", "diagnostics", [])
    orch, core, _ = chain(panel_seed, monkeypatch)
    requests = []
    async def record(request):
        requests.append(request)
        yield ModelStreamEvent.text_delta(request.request_id, "Ordinary model reply.")
        yield ModelStreamEvent.done(request.request_id)
    monkeypatch.setattr(core.adapter, "stream", record)
    return orch, core, requests


def test_missing_definitions_are_asked_before_any_model_request(panel_seed, monkeypatch):
    orch, core, requests = setup_ask(panel_seed, monkeypatch, {})
    answer = asyncio.run(core.prompt(QUESTION))
    assert requests == []
    assert all(s in answer for s in ("剂量", "缓解", "dose", "outcome", "毫克", "1"))
    assert not orch.operation_store.list_records()
    assert not orch._current_plan(core.session_id)
    changed = asyncio.run(core.prompt("请比较各组的样本量。"))
    assert len(requests) == 1 and "Ordinary" in changed


def test_registered_units_reach_first_request_without_an_extra_read(panel_seed, monkeypatch):
    _, core, requests = setup_ask(panel_seed, monkeypatch, {"dose": "剂量（毫克）", "outcome": "缓解"}, {"outcome": {"0": "持续", "1": "缓解"}})
    answer = asyncio.run(core.prompt(QUESTION))
    assert len(requests) == 1 and "Ordinary" in answer
    packets = [json.loads(m["content"]) for m in requests[0].messages if m.get("name") == "workbench_data_prefetch"]
    contrast = packets[0]["context"]["observations"]["probability_change"]
    assert contrast == {"dose": {"outcome": {"delta": "-2"}}}
    assert "postestimation.discrete_change" in packets[0]["guidance"]


def test_additional_independent_work_and_other_estimands_use_ordinary_turn(panel_seed, monkeypatch):
    _, core, requests = setup_ask(panel_seed, monkeypatch, {})
    for question in ("先汇总各组的样本量。再说明剂量每减少 2 毫克，缓解的概率会提高多少？",
                     "Report the average marginal effect of dose on the probability scale."):
        assert "Ordinary" in asyncio.run(core.prompt(question))
    assert len(requests) == 2


def test_column_label_without_positive_event_coding_needs_clarification(panel_seed, monkeypatch):
    _, core, requests = setup_ask(panel_seed, monkeypatch, {"dose": "剂量（毫克）", "outcome": "缓解"},
                                  {"outcome": {"0": "缓解", "1": "未缓解"}})
    answer = asyncio.run(core.prompt(QUESTION))
    assert not requests
    assert "取 1" in answer and "原始单位" not in answer


def test_ambiguous_labels_do_not_choose_a_predictor(panel_seed, monkeypatch):
    _, core, requests = setup_ask(panel_seed, monkeypatch, {"dose": "剂量（毫克）", "quarter": "剂量（克）"},
                                  {"outcome": {"0": "未缓解", "1": "缓解"}})
    answer = asyncio.run(core.prompt(QUESTION))
    assert not requests
    assert "哪一列表示" in answer and "原始单位" in answer and "取 1" not in answer


@pytest.mark.parametrize("declared", ["user", "registered", "reversed"])
def test_source_definitions_are_checked_against_the_actual_approved_contrast(tmp_path, declared):
    from pathlib import Path
    from fastapi.testclient import TestClient
    from tests.test_agent_plan_preflight import SESSION, _execute_tool
    from tests.test_read_only_analysis import _Fixture
    from workbench.agent.chains import ChainStore
    from workbench.app import app
    from workbench.orchestrator import run_workflow

    runtime = _Fixture(tmp_path)
    runtime.orchestrator.execution_mode = "ask"
    labels = {} if declared == "user" else {
        "variable_labels": {"x1": "工资（千元人民币）", "yb": "是否就业"},
        "value_labels": {"yb": {"0": "失业", "1": "就业"} if declared == "registered" else {"0": "就业", "1": "失业"}}}
    fit = run_workflow(runtime.project_root, [Path(__file__).parent / "fixtures/postestimation/data.csv"],
                       mode="auto", model_type="logit", y="yb", x=["x1", "x2"], labels=labels)
    run = fit["run_id"]
    ChainStore(runtime.repository.root).activate("chain-a", active_head_run_id=run)
    _, core = runtime.orchestrator._chain("chain-a")
    question = "工资每减少 2 千元，就业的概率变化多少？"
    initial = asyncio.run(core.prompt(question))
    if declared == "user":
        assert "哪一列表示" in initial
        asyncio.run(core.prompt("x1 表示工资，以千元为单位；yb=1 表示就业。"))
    elif declared == "reversed":
        assert "取 1" in initial
    assert not runtime.orchestrator.operation_store.list_records()
    source = {"run_id": run, "artifact_id": "cleaned_dataset"}
    step = {"step_id": "compare", "operation_id": "postestimation.discrete_change", "spec": {
        "model_ref": "model:logit_1", "variable": "x1", "delta": -2, "at": "observed_average"}}
    client = TestClient(app, base_url="http://127.0.0.1")
    params = {"project_root": str(runtime.project_root)}
    preview = client.post("/operations/run", params=params, json={"mode": "preview", "request_id": "early-test",
        "target": {"kind": "dataset_node", "node_id": "stage:cleaned", **source}, "steps": [step]}).json()
    confirmation = {key: preview[key] for key in ("request_id", "preview_id", "fingerprint")}
    executed = client.post("/operations/run", params=params, json={"mode": "confirm", **confirmation}).json()
    ref, = executed["steps"][0]["artifact_refs"]
    confirmed_ids = [r.record_id for r in runtime.orchestrator.operation_store.list_records()]
    assert confirmed_ids
    plan = _execute_tool(runtime, "update_plan", {"question": question,
        "steps": [{"step_id": "compare", "title": "Compare", "operation_ids": [step["operation_id"]]}],
        "completion": {"scope": "question", "playbooks": [], "source": source},
        "completion_evidence": {"results": [{"run_id": run, "artifact_id": ref["artifact_id"]}]}})
    assert plan.output["saved"]
    checked = _execute_tool(runtime, "inspect_analysis_completion", {}).output
    assert checked["status"] == ("partial" if declared == "reversed" else "requirements_met"), checked
    if declared == "user":
        definition = checked["user_probability_definition"]
        assert definition["delta"] == -2 and definition["fields"]["unit"]["value"] == 1000
        assert definition["fields"]["unit"]["source"]["session_id"] == SESSION
    assert [r.record_id for r in runtime.orchestrator.operation_store.list_records()] == confirmed_ids


def test_report_with_embedded_conditional_request_uses_declared_currency_and_event(panel_seed, monkeypatch):
    _, core, requests = setup_ask(panel_seed, monkeypatch, {"dose": "成本（千元人民币）", "outcome": "是否恢复"},
                                  {"outcome": {"0": "未恢复", "1": "恢复"}})
    question = "请编一份研究报告。控制组别，回答：如果每个样本的成本都降低2万元，平均恢复概率会变化多少个百分点？请解释局限性。"
    asyncio.run(core.prompt(question))
    [request] = requests
    packet, = [json.loads(m["content"]) for m in request.messages if m.get("name") == "workbench_data_prefetch"]
    assert packet["context"]["observations"]["probability_change"] == {"dose": {"outcome": {"delta": "-20"}}}
