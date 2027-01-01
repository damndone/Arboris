"""An approved focused question exposes only its own verified, persisted HTML.

A missing focused proof resumes the evidence work in the originating command."""
import asyncio
import hashlib
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from fastapi.testclient import TestClient
import pytest
from scripts.agent_eval.runner import _confirm
from tests.test_agent_routes import _config
from workbench.agent.context_tools import InspectNodeContextRequest, NodeOperationContextProvider
from workbench.agent.model import ModelStreamEvent
from workbench.agent.runtime_adapter import headless_runtime_scope
from workbench.app import app
from workbench.cli_agent import continue_headless, run_headless
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from tests.test_agent_core_restart import ProcessLost
from tests.test_v192_agent_completion_controller import (
    CONTINUE,
    SESSION,
    analysis,
    attach,
    latest,
    report_count,
    report_due,
)
from tests.test_v192_agent_completion_scope import interrupt_after_candidate
from workbench.agent.completion_saved_report import published_report
from workbench.agent.report_exploration_tables import exploration_table
from tests.test_manual_reports import draft, report_case
from tests.test_v192_agent_completion_report_intent import full_report, registry
from workbench.agent.report_intent import validate_text
from workbench.agent.tools import ToolVisibleError
from workbench.services.manual_reports import list_manual_reports
from tests.test_agent_completion_recovery_wording import _core
from workbench.agent.recovery import prepare_completion_recovery


@contextmanager
def confirmed_report(tmp_path, question, contract):
    root = create_project(tmp_path, "cohort").root
    fit = run_workflow(root, [Path(__file__).parent / "fixtures/postestimation/data.csv"], mode="auto",
                       model_type="logit", y="yb", x=["x1", "x2"],
                       labels={"variable_labels": {"x1": "收入（千元）", "yb": "住房"},
                               "value_labels": {"yb": {"0": "无住房", "1": "拥有住房"}}})
    run = fit["run_id"]
    context = NodeOperationContextProvider(root).inspect_node_context(InspectNodeContextRequest(
        request_id="source", owner_run_id=run, op_node_id="stage:cleaned", active_head_run_id=run))
    steps = [{"step_id": "contrast_report", "title": "Compare probabilities and save the report",
              "operation_ids": ["postestimation.discrete_change", "report.compose"]}]
    plan = {"question": question, "steps": steps, "completion": {**contract,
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
        yield SimpleNamespace(client=client, root=root, run=run, session=session, params=params, options=options,
                              events=events, answer=answer)


def test_confirmed_html_is_bound_to_the_exact_question_across_reopen(tmp_path):
    question = "请说明收入每增加 1 万元，拥有住房的概率变化多少。请保存报告。"
    with confirmed_report(tmp_path, question, {"scope": "question", "playbooks": []}) as case:
        client, root, run, session, params, options, events, answer = (getattr(case, name) for name in (
            "client", "root", "run", "session", "params", "options", "events", "answer"))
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


ANALYSIS = "请做完整分析并保存报告。请说明收入每增加 1 万元，拥有住房的概率变化多少。"


def test_an_unfinished_analysis_links_its_verified_report_as_interim_and_keeps_the_gaps(tmp_path):
    with confirmed_report(tmp_path, ANALYSIS, {"scope": "analysis", "playbooks": ["outcome_family"]}) as case:
        answer = case.answer
        report = answer["saved_report"]
        assert report["interim"] is True and answer["content"].startswith("已记录结果。")
        assert answer["verification"]["status"] == "unverified" and answer["verification"]["unverified"]
        downloaded = case.client.get(f"/runs/{case.run}/artifacts/{report['artifact_id']}", params=case.params)
        assert hashlib.sha256(downloaded.content).hexdigest() == report["sha256"]
        assert any(e["event_type"] == "message_end" and e["payload"].get("saved_report") == report for e in case.events)
        aside = asyncio.run(run_headless(case.root, "这个样本有缺失值吗？", session_id=case.session, **case.options))
        assert "saved_report" not in aside["assistant"]
        reopened = case.client.get(f"/agent/sessions/{case.session}", params=case.params).json()
        assert [m["saved_report"] for m in reopened["messages"] if "saved_report" in m] == [report]


def test_an_interim_report_with_changed_bytes_or_sources_is_not_linked(tmp_path):
    from workbench.agent.completion import _Products
    from workbench.agent.completion_saved_report import interim_report
    from workbench.agent.plans import PlanStore

    with confirmed_report(tmp_path, ANALYSIS, {"scope": "analysis", "playbooks": ["outcome_family"]}) as case:
        plan = PlanStore(case.root / "workbench").current(case.session)
        found = interim_report(case.root, case.session, plan, _Products(case.root))
        assert found["report"]["sha256"] == case.answer["saved_report"]["sha256"]
        assert interim_report(case.root, "another-session", plan, _Products(case.root)) is None
        other = {**plan.completion, "source": {**plan.completion["source"], "artifact_id": "missing"}}
        assert interim_report(case.root, case.session, replace(plan, completion=other), _Products(case.root)) is None
        assert interim_report(case.root, case.session, replace(plan, delivery_request_sha256="0" * 64), _Products(case.root)) is None
        html = next(path for path in (case.root / "runs" / case.run).rglob("*.html")
                    if hashlib.sha256(path.read_bytes()).hexdigest() == found["report"]["sha256"])
        html.write_bytes(html.read_bytes() + b"<!-- changed -->")
        assert interim_report(case.root, case.session, plan, _Products(case.root)) is None


@pytest.mark.parametrize("change", [
    {"stop_reason": "tool_calls"}, {"error": "failed"}, {"numeric_check": {"unverified": [1]}}, {"method_check": {"finding": 1}},
    {"review_pending": True}, {"completion_report_pending": True}, {"analysis_completion": {"status": "out_of_scope"}},
    {"completion_check": {"status": "partial", "missing": ["logit:model:logit"]}},
])
def test_an_interim_report_is_linked_only_from_a_checked_partial_reply(change):
    ref = {"run_id": "run", "artifact_id": "html", "sha256": "a" * 64}
    payload = {"role": "assistant", "stop_reason": "stop", "analysis_completion": {"status": "partial"},
               "completion_check": {"status": "partial", "missing": ["logit:model:logit"],
                                    "interim_report": {"report": ref, "question_sha256": "b" * 64}}}
    assert published_report(payload) == {**ref, "interim": True}
    assert published_report({**payload, **change}) is None


@pytest.mark.parametrize("decision", ["confirmed", "declined", "revised", "pending"])
def test_interrupted_report_publication_respects_the_current_card_decision(report_due, monkeypatch, decision):
    case = report_due
    core = attach(case, "unused", mode="ask", journal=True)
    core._user_text = CONTINUE
    payload = {"content": "The estimates are ready.", "stop_reason": "stop", "completion_check": core.completion_check()}
    core._prepare_completion_candidate(payload, model_text=payload["content"])
    assert payload["completion_report_pending"]
    turn = asyncio.run(interrupt_after_candidate(core, CONTINUE, payload, terminal=False))
    before = report_count(case)
    with monkeypatch.context() as fail:
        def interrupt(*args, **kwargs):
            raise ProcessLost()
        fail.setattr(core, "_finish_proposal_ready", interrupt)
        with pytest.raises(ProcessLost):
            asyncio.run(core.resume(turn))
    original = core._ready_proposal
    assert original and report_count(case) == before
    proposal = case.orchestrator.proposal_store.latest_revision(original["proposal_id"])
    if decision == "confirmed":
        assert asyncio.run(case.runner(proposal, "user")).status == "completed"
    elif decision == "declined":
        case.orchestrator.decline_proposal(proposal.proposal_id, actor_type="user",
                                            expected=(proposal.revision, proposal.fingerprint))
    elif decision == "revised":
        revised = case.orchestrator.revise_proposal(proposal.proposal_id, base_revision=proposal.revision,
            changes=proposal.changes, expected_effect=["Review the revised report request."])
        assert revised.revision > proposal.revision
    reply = asyncio.run(core.resume(turn))
    state = latest(case)
    assert not core.adapter.requests and report_count(case) == before + int(decision == "confirmed")
    cards = [e.payload["proposal"] for e in case.repository.get_branch(SESSION)
             if e.payload.get("message_type") == "operation_proposal"
             and e.payload["proposal"]["changes"].get("steps", [{}])[0].get("operation_id") == "report.compose"]
    assert [c["proposal_id"] for c in cards] == [proposal.proposal_id]
    if decision == "pending":
        assert state["stop_reason"] == "proposal_ready" and core._ready_proposal["proposal_id"] == proposal.proposal_id
    else:
        assert state["stop_reason"] == "stop" and core._ready_proposal is None
    expected = {"pending": "awaiting_approval", "confirmed": "completed", "declined": "partial", "revised": "partial"}[decision]
    assert state["analysis_completion"]["status"] == expected
    assert ("Workbench: ANALYSIS COMPLETE" in reply) == (decision == "confirmed")


def test_summary_table_preserves_group_column_and_missing_estimates():
    source = {"run_id": "r", "artifact_id": "summary", "sha256": "a" * 64}
    stats = {"obs": 1, "mean": 2.345678901234567, "std_dev": None, "min": 2.345678901234567, "max": 2.345678901234567}
    table = exploration_table({"operation": "summarize", "group_by": "year", "groups": [
        {"value": 2010, "variables": {"outcome": stats}}]}, source)
    assert table["columns"] == ["year", "Variable", "N", "Mean", "SD", "Min", "Max"]
    assert table["rows"] == [[2010, "outcome", 1, stats["mean"], None, stats["min"], stats["max"]]]
    assert table["source"] == source
    assert exploration_table({"operation": "summarize_detail", "variables": {"x": stats}}, source) is None


def test_grouped_frequency_keeps_missing_and_distinct_denominators():
    table = exploration_table({"operation": "tabulate", "group_by": "group", "groups": [{
        "value": "A", "frequency_weight": "weight", "variables": {"region": {"distinct": 105, "truncated": True}},
        "rows": [{"variable": "region", "value": "North", "count": 3, "percent": 75.0, "valid_percent": 100.0},
                 {"variable": "region", "value": None, "count": 1, "percent": 25.0, "valid_percent": None}]}]}, {})
    assert table["columns"] == ["group", "Variable", "Value", "Frequency", "Percent", "Valid percent"]
    assert table["rows"][-1] == ["A", "region", None, 1, 25.0, None]
    assert "weight" in " ".join(table["notes"]) and "105" in " ".join(table["notes"])


def test_unavailable_or_uncategorized_fields_keep_the_scalar_fallback():
    result = {"operation": "summarize", "variables": {"wage": {"obs": 2, "mean": 5}}}
    assert exploration_table(result, {}) is None
    assert exploration_table({"operation": "tabulate", "variables": {}, "rows": []}, {}) is None
    assert exploration_table({"operation": "misstable", "variables": {"wage": {"missing": 0}}}, {}) is None


@pytest.mark.parametrize("replacement", ["coefficient/x/p_value", "model/nobs"])
def test_a_registered_but_different_value_cannot_replace_the_principal_estimate(report_case, replacement):
    _, _, run, _ = report_case
    data = draft(report_case)
    facts = {f["field"]: f for f in data["facts"]}
    count, effect, wrong = [facts[field]["id"] for field in ("model/nobs", "coefficient/x/estimate", replacement)]
    intent = {"report_standard": "journal_full_v1", "run_id": run.run_id,
              "source_fingerprint": data["source_fingerprint"], "report_id": None,
              "fact_ids": list(dict.fromkeys([count, effect, wrong])), "figure_ids": []}
    call = registry(report_case)
    result = call("save_report_version", intent, title="Results", text=full_report(count, wrong))
    assert not result.ok and "principal_result_missing" in str(result.error_details)
    assert list_manual_reports(run.root) == []
    result = call("save_report_version", intent, title="Results", text=full_report(count, effect))
    assert result.ok and list_manual_reports(run.root)[0]["id"] == result.output["report_id"]


def test_a_literal_next_to_a_value_marker_does_not_inherit_its_citation(report_case):
    facts = draft(report_case)["facts"]
    fields = {f["field"]: f["id"] for f in facts}
    effect = fields["coefficient/x/estimate"]
    body = full_report(fields["model/nobs"], effect)
    text = body.replace("estimate [[v:", "estimate 976.54 [[v:")
    with pytest.raises(ToolVisibleError, match="numeric_citation_missing|numeric_value_mismatch"):
        validate_text(text, {"facts": facts, "figures": []})


def test_missing_focused_evidence_requests_only_the_missing_field(tmp_path):
    question = "What type is the site column?"
    core, payload, entry = _core(tmp_path, question)
    from workbench.canonical import sha256_canonical
    payload["completion_check"] = {
        "status": "partial", "scope": "question", "missing": ["question:field_evidence"],
        "recovery_action": "inspect_and_repair", "recovery_scope": "focused_evidence",
        "recovery_question_sha256": sha256_canonical(question),
        "next_step": "Inspect the registered site field using inspect_data_schema.",
    }

    assert prepare_completion_recovery(core, payload, entry)
    assert prepare_completion_recovery(core, payload, entry)
    repairs = [e.payload for e in core.repository.get_branch(core.session_id)
               if e.payload.get("message_type") == "completion_recovery"]
    assert len(repairs) == 1
    text = repairs[0]["content"]
    assert payload["completion_check"]["next_step"] in text
    assert "primary model" not in text and "update_plan" not in text


def test_unproved_final_answer_keeps_its_words_and_is_marked_unverified_beside_them():
    from workbench.agent.completion import qualify_protocol_markers, verification_view
    from workbench.agent.completion_status import decide
    check = {"scope": "question", "status": "partial", "missing": ["question:fit_step_receipt"],
             "recovery_scope": "focused_evidence"}
    content = qualify_protocol_markers("FINAL ANSWER: 2.87", "delivery status unverified")
    payload = {"content": content, "stop_reason": "stop", "completion_check": check}
    decide(payload, "en")
    assert payload["content"].startswith("FINAL ANSWER: 2.87")
    assert payload["analysis_completion"]["status"] == "partial"
    view = verification_view(check)
    assert view["status"] == "unverified" and view["unverified"]
