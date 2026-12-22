"""User-visible findings, report corrections, step guidance and terminal markers use the actual turn."""

import asyncio
import hashlib
import json

import pytest

from tests.test_agent_core_restart import setup
from tests.test_llm_chat import _install_upstream, _ok_upstream, api, configured_env, isolated_provider_store
from tests.test_report_quality import _complete_report
from tests.test_v192_agent_completion_controller import (
    MARKERS,
    SESSION,
    analysis,
    attach,
    compose,
    latest,
    report_count,
    report_due,
    respond,
)
from tests.test_v192_agent_prefetch import chain, panel_seed
from workbench.agent.completion import partial_notice
from workbench.agent.model import ModelStreamEvent
from workbench.artifacts import register_artifact, write_json


@pytest.mark.parametrize("words,raw,journal", [
    ("The findings and limits are in the report.", False, True),
    ("The analysis is complete.", False, False),
    ('The requested phrase is “ANALYSIS COMPLETE”.', True, True),
    ("模型回复：分析完成。", True, False),
])
def test_verified_existing_report_closes_the_public_turn_with_distinct_marker_sources(report_due, words, raw, journal):
    case = report_due
    compose(case)
    records = report_count(case)
    checked = case.orchestrator._completion_check(SESSION)
    assert checked["status"] == "requirements_met"
    core = attach(case, words, journal=journal)
    reply = respond(core)
    assert reply.splitlines()[-1] == "Workbench: ANALYSIS COMPLETE"
    assert latest(case)["content"] == reply
    state = latest(case)["analysis_completion"]
    assert state["status"] == "completed" and state["server_marker"] is True
    assert state["model_marker"] is raw
    assert state["model_response_sha256"] == hashlib.sha256(words.encode()).hexdigest()
    assert state["report"] == checked["assembled_report"]
    assert len(state["report"]["sha256"]) == 64
    assert len(core.adapter.requests) == 1 and report_count(case) == records


@pytest.mark.parametrize("mode,journal", [("ask", True), ("auto", False)])
def test_report_only_gap_uses_actual_mode_approval_without_another_model_turn(report_due, mode, journal):
    case = report_due
    words = "The fitted results are available."
    core = attach(case, words, mode=mode, journal=journal)
    existing = report_count(case)
    reply = respond(core, steps=2)
    assert len(core.adapter.requests) == 1
    if mode == "ask":
        assert latest(case)["stop_reason"] == "proposal_ready"
        assert report_count(case) == existing
        assert not any(marker in reply for marker in MARKERS)
        proposal = core._ready_proposal
        assert [s["operation_id"] for s in proposal["changes"]["steps"]] == ["report.compose"]
        assert proposal["session_id"] == SESSION
    else:
        assert reply.splitlines()[-1] == "Workbench: ANALYSIS COMPLETE"
        assert latest(case)["analysis_completion"]["server_marker"] is True
        assert report_count(case) == existing + 1
        assert case.orchestrator._completion_check(SESSION)["status"] == "requirements_met"


def test_numeric_finding_withholds_even_a_literal_provider_marker(report_due):
    case = report_due
    compose(case)
    words = "The coefficient was -0.080. ANALYSIS COMPLETE"
    core = attach(case, words)
    reply = respond(core)
    assert latest(case)["numeric_check"]["unverified"]
    assert not any(marker in reply for marker in MARKERS)
    state = latest(case)["analysis_completion"]
    assert state["model_marker"] is True and state["server_marker"] is False
    assert state["status"] == "partial"
    assert "model_text" not in state


def test_unfinished_other_requirements_never_schedule_the_report_or_publish_a_marker(analysis):
    case = analysis
    words = "ANALYSIS COMPLETE"
    core = attach(case, words)
    reply = respond(core)
    assert not any(marker in reply for marker in MARKERS)
    assert report_count(case) == 0
    state = latest(case)["analysis_completion"]
    assert state["model_marker"] is True and state["server_marker"] is False
    assert state["status"] == "partial"


def test_plain_question_preserves_a_quoted_marker_without_server_completion(analysis):
    words = 'The label "ANALYSIS COMPLETE" means the workflow recorded a status.'
    core = attach(analysis, words)
    reply = respond(core, "What does the label ANALYSIS COMPLETE mean?")
    assert words in reply
    state = latest(analysis)["analysis_completion"]
    assert state["model_marker"] is True and state["server_marker"] is False
    assert report_count(analysis) == 0


def test_a_truncated_completion_claim_keeps_the_provider_failure_without_finishing(report_due):
    from workbench.agent.model import ModelStreamEvent

    class Interrupted:
        async def stream(self, request):
            yield ModelStreamEvent.text_delta(request.request_id, 'Saved findings. ANALYSIS COMPLETE')
            yield ModelStreamEvent.done(request.request_id, finish_reason='length')

    case = report_due
    core = attach(case, "unused", journal=True)
    core.adapter = Interrupted()
    original_count = report_count(case)
    reply = respond(core)
    item = latest(case)
    assert item["stop_reason"] == "error" and item["error"] == "provider_output_limit"
    assert "Saved findings." in reply
    assert item["analysis_completion"]["model_marker"] is True
    assert item["analysis_completion"]["server_marker"] is False
    assert not any(marker in reply for marker in MARKERS)
    assert report_count(case) == original_count


def test_wal_restart_after_the_report_receipt_does_not_run_the_report_again(report_due, monkeypatch):
    from tests.test_agent_core_restart import ProcessLost

    case = report_due
    core = attach(case, "The results are ready.", mode="auto", journal=True)
    original = core._finish_assistant
    async def lose_after_receipt(payload, *args, **kwargs):
        if payload.get("completion_report_attempted") and not payload.get("research_review"):
            raise ProcessLost()
        return await original(payload, *args, **kwargs)
    monkeypatch.setattr(core, "_finish_assistant", lose_after_receipt)
    before = report_count(case)
    with pytest.raises(ProcessLost):
        respond(core, steps=3)
    assert report_count(case) == before + 1
    [turn] = core.turn_journal.store.list_active()
    monkeypatch.setattr(core, "_finish_assistant", original)
    reply = asyncio.run(core.resume(turn.turn_id))
    assert reply.splitlines()[-1] == "Workbench: ANALYSIS COMPLETE"
    assert len(core.adapter.requests) == 1 and report_count(case) == before + 1
    assert latest(case)["analysis_completion"]["server_marker"] is True


@pytest.mark.parametrize("repair", [True, False])
@pytest.mark.parametrize("error", ["wrong_value", "missing_estimate", "uncited"])
def test_final_journal_attempt_supplies_the_actual_estimate(api, configured_env, monkeypatch, error, repair):
    packet = {"report_standard": "journal_full_v1", "report_scope": {"run_id": "fit", "node_count": 1},
              "fact_table": [{"id": "c1", "field": "coefficient/x/estimate", "value": 1.25},
                             {"id": "c2", "field": "coefficient/x/p_value", "value": 0.01},
                             {"id": "c3", "field": "coefficient/z/estimate", "value": 98.5}],
              "figures": [], "excluded_fact_ids": ["c3"], "required_capabilities": ["regression"],
              "capability_manifest": [{"capability_id": "regression", "provider_id": "evidence.regression.v1"}]}
    body = {"mode": "workbench_report_v1", "question": "Write a report.", "packet": packet}
    supported = "1.25 [[c:c1]]"
    valid = _complete_report().replace("[[fig:coef_plot]]", "").replace("2.0 [[c:c1]]", supported)
    table = "| Variable | Estimate | p-value |\n| --- | --- | --- |\n| x | 1.25 [[c:c1]] | 0.01 [[c:c2]] |"
    valid = valid.replace("### Main estimate", "### Main estimate\n\n" + table)
    bad = valid.replace(supported, {"wrong_value": "125 [[c:c1]]", "missing_estimate": "[[c:c1]]",
                                    "uncited": "125"}[error])
    prompts = []
    def handler(request):
        messages = json.loads(request.content)["messages"]
        assert "Markdown table in Results" in messages[0]["content"]
        assert "open the Abstract with the principal conclusion" in messages[0]["content"]
        prompts.append(messages[-1]["content"])
        if repair and len(prompts) == 3 and supported in prompts[-1]:
            return _ok_upstream(valid)
        return _ok_upstream(bad)
    _install_upstream(monkeypatch, handler)
    response = api.post("/llm/chat", json=body)
    assert len(prompts) == 3, response.text
    for prompt in prompts[1:]:
        assert supported in prompt and "98.5 [[c:c3]]" not in prompt
        assert "no numeric tokens anywhere" not in prompt
    if repair:
        assert response.status_code == 200, response.text
        assert response.json()["report_quality"]["status"] == "exportable"
        assert table in response.json()["text"]
    else:
        assert response.status_code == 502 and response.json()["error"]["details"]["retry_count"] == 2

def test_final_correction_keeps_attributed_fact_values_under_the_project_egress_policy(
    api, configured_env, monkeypatch, tmp_path
):
    from workbench.egress import EgressPolicy, save_policy

    save_policy(tmp_path, EgressPolicy(columns={"sensitive": "restricted"}))
    packet = {"report_standard": "journal_full_v1", "report_scope": {"run_id": "fit", "node_count": 1},
              "fact_table": [{"id": "c1", "field": "coefficient/x/estimate", "value": 91.243,
                              "column": "sensitive"}], "figures": [], "required_capabilities": []}
    seen = _install_upstream(monkeypatch, lambda request: _ok_upstream("## Results\nUncited 450"))
    reply = api.post("/llm/chat", json={"project_root": str(tmp_path), "mode": "workbench_report_v1",
                                       "question": "Write a report.", "packet": packet})
    assert reply.status_code == 502 and len(seen) == 3, reply.text
    assert all("91.243" not in request.content.decode() for request in seen)


def test_missing_comparison_definition_identifies_the_persons_decision():
    check = {
        'status': 'partial', 'missing': ['plan:step:compare'],
        'criteria_verification': {'missing_plan_steps': [{
            'step_id': 'compare', 'title': 'Compare hourly wages',
            'operation_ids': ['test.t_tests'], 'expected_outputs': ['Group comparison'],
            'reason': 'approved_output_definition_missing',
        }]},
    }
    for language, prompt in [('en', 'Confirm'), ('zh', '确认')]:
        notice = partial_notice(check, language)
        assert 'Compare hourly wages' in notice
        assert prompt in notice
        assert 'say "continue"' not in notice.lower() and '回复「继续」' not in notice


def test_plan_verification_response_preserves_the_pinned_proposal_receipt():
    from pydantic import TypeAdapter
    from workbench.http.responses.agent import PlanCriteriaVerification

    proof = {'step_id': 'comparison', 'operation_id': 'test.t_tests',
             'operation_record_id': 'record', 'artifacts': [
                 {'run_id': 'run', 'artifact_id': 'comparison', 'sha256': 'f' * 64}]}
    response = {'plan_id': 'plan', 'plan_version': 1, 'basis_sha256': 'c' * 64,
                'status': 'requirements_met', 'requirements': [], 'unbound_slots': [],
                'verified_proposal_outputs': [proof]}
    assert TypeAdapter(PlanCriteriaVerification).validate_python(response) == response


@pytest.mark.parametrize("reason", ["stop", "error", "aborted"])
def test_terminal_marker_uses_original_provider_bytes(tmp_path, reason):
    words = "ANALYSIS COMPLETE  \n"

    class Adapter:
        async def stream(self, request):
            yield ModelStreamEvent.text_delta(request.request_id, words)
            if reason == "error":
                yield ModelStreamEvent.from_error(request.request_id, "provider_error")
            else:
                yield ModelStreamEvent.done(request.request_id, reason)

    core, _, repository = setup(tmp_path, Adapter())
    core.completion_check = lambda: {"status": "partial", "missing": ["report:registered_nonempty"]}
    asyncio.run(core.prompt("Please complete the analysis.", budget={"max_steps": 1, "timeout_s": 30}))
    payload = next(entry.payload for entry in reversed(repository.get_branch("session-a"))
                   if entry.payload.get("role") == "assistant" and entry.payload.get("stop_reason") == reason)
    state = payload["analysis_completion"]
    assert state["model_response_sha256"] == hashlib.sha256(words.encode()).hexdigest()
    assert state["model_marker"] is True
    assert state["server_marker"] is False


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
