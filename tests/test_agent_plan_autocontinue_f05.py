"""HTTP boundary used by the composer's Auto approval action, with a local scripted adapter."""
import json
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from tests import test_read_only_analysis as workflow_fixture
from tests.test_agent_plan_preflight import _arguments
from tests.test_agent_routes import _config
from tests.test_data_column_cast import _register_source_node_identity
from workbench import analysis_ledger
from workbench.agent.model import ModelStreamEvent
from workbench.agent.plans import PlanStep, PlanStore, merge
from workbench.agent.runtime_adapter import headless_runtime_scope
from workbench.app import app


# The six IDs, dependencies, operation kinds and first tool spec from the
# 2026-12-02 state-policy-did plan. Only the fixture's registered target changes.
STEPS = (
    PlanStep("s1_cohort_counts", "Cohort sizes", ("statistical.explore",)),
    PlanStep("s2_year_path", "Outcome path by year", ("statistical.explore",), ("s1_cohort_counts",)),
    PlanStep("s3_cohort_intensity", "Cohort profile", ("statistical.explore",), ("s1_cohort_counts",)),
    PlanStep("s4_sa", "Sun-Abraham", ("model.genesis",), ("s1_cohort_counts",)),
    PlanStep("s5_cs", "Callaway-Sant'Anna", ("model.genesis",), ("s1_cohort_counts",)),
    PlanStep("s6_report", "Comparison report", ("report.compose",), ("s4_sa", "s5_cs")),
)


@pytest.mark.parametrize(("mode", "require_card"), [("auto", False), ("auto", True), ("ask", False)])
def test_did_plan_approval_actions_preserve_run_authority(tmp_path, monkeypatch, mode, require_card):
    dataset = Path(__file__).resolve().parents[1] / "examples/datasets/cs_did_staggered.csv"
    monkeypatch.setattr(workflow_fixture, "_frame", lambda: pd.read_csv(dataset))
    fixture = workflow_fixture._Fixture(tmp_path)
    _register_source_node_identity(fixture.project_root, fixture.run_id)
    session_id = "main-session"
    policy = "auto_read_only" if mode == "auto" else "proposal_only"
    fixture.repository.update_metadata(session_id, execution_mode=mode, execution_policy=policy)
    if require_card:
        (fixture.repository.root / "agent-permissions.json").write_text(json.dumps(
            {"ask": [{"class": "analyze", "operation_id": "statistical.explore"}]}))
    question = "Describe cohorts and compare the two staggered-adoption estimators."
    plan = merge(None, question=question, criteria=["Tabulate cohort sizes."], steps=STEPS,
                 budget={"steps": 6, "inferential": 6, "wall_s": 1200}, allowed_classes=["analyze", "derive"])
    PlanStore(fixture.repository.root).save(session_id, plan)
    first = _arguments(fixture, [{"step_id": "s1_cohort_counts", "operation_id": "statistical.explore",
                                  "spec": {"operation": "tabulate", "selected_columns": ["first_treated_year"]}}])
    requests = []

    class FirstStep:
        async def stream(self, request):
            requests.append(request)
            if len(requests) == 1:
                yield ModelStreamEvent.tool_call_delta(request.request_id, {
                    "tool_call_id": "cohort-counts", "tool_id": "run_operation", "arguments": first})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "The cohort table is available.")
                yield ModelStreamEvent.done(request.request_id)

    params = {"project_root": str(fixture.project_root)}
    path = f"/agent/sessions/{session_id}"
    with headless_runtime_scope(adapter_factory=lambda _: FirstStep(), config=_config()):
        with TestClient(app, base_url="http://127.0.0.1") as client:
            for _ in range(2):
                approved = client.post(path + "/plan/approve", params=params, json={"version": plan.version})
                assert approved.status_code == 200, approved.text
                assert approved.json()["plan"]["status"] == "approved"
            assert not requests
            if mode == "auto":
                # The composer's approval action dispatches /continue; no /turns or user prompt is sent.
                response = client.post(path + "/continue", params=params,
                                       json={"execution_mode": mode, "execution_policy": policy})
                assert response.status_code == 200, response.text
            # Reload the plan as a reconnecting observer. This must never dispatch a second fit.
            saved = client.get(path + "/plan", params=params).json()["plan"]
    records = fixture.orchestrator.operation_store.list_records()
    assert len([e for e in analysis_ledger.read(fixture.project_root) if e.get("event_type") == "criteria_fixed"]) == 1
    if require_card:
        receipts = [json.loads(e.payload["content"]) for e in fixture.repository.get_branch(session_id)
                    if e.payload.get("role") == "tool"]
        assert any(r.get("output", {}).get("requires_confirmation") for r in receipts)
        assert not records and saved["steps"][0]["status"] != "done"
    elif mode == "auto":
        assert saved["steps"][0]["status"] == "done", [
            json.loads(e.payload["content"]) for e in fixture.repository.get_branch(session_id)
            if e.payload.get("role") == "tool"]
        assert all(s["status"] == "pending" for s in saved["steps"][1:])
        assert [(r.operation_id, r.status) for r in records if r.workflow_step_id] == [
            ("statistical.explore", "completed")]
        assert not any(e.payload.get("role") == "user" for e in fixture.repository.get_branch(session_id))
    else:
        assert not requests and not records and all(s["status"] == "pending" for s in saved["steps"])
