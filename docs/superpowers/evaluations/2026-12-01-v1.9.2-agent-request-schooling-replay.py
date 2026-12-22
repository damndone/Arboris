"""Run the two offline Schooling Returns IV workflows using the preserved demo as input."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from tests.test_agent_routes import _config
from tests.test_v192_agent_request_projection import setup
from workbench.agent.model import ModelStreamEvent, provider_request_parts
from workbench.agent.operations import OperationRecordStore
from workbench.agent.runtime_adapter import headless_runtime_scope
from workbench.app import app
from workbench.cli_agent import run_headless
from workbench.egress import guard_outgoing_messages
from workbench.projects import create_project

OLS = "20261201_061106_794681_378a8c58"
IV = "20261201_061408_144471_48be0c23"


def original_question(source, session):
    path = source / "workbench/agent-sessions" / f"agent_chain_{session}.jsonl"
    with path.open() as stream:
        for line in stream:
            message = json.loads(line)["payload"]
            if message.get("role") == "user":
                return message["content"]
    raise ValueError("Original question missing")


def card(root, question):
    calls = []

    class ScriptedProposal:
        config = _config()

        async def stream(self, request):
            wire, _ = provider_request_parts(request, reasoning_source=None)
            wire = guard_outgoing_messages(wire, base_url="https://offline.invalid")
            if not calls:
                name = "inspect_operation_contract"
                args = {"owner_run_id": OLS, "active_head_run_id": OLS, "op_node_id": "model:ols_1",
                        "operation_id": "operation.multi_step", "step_operation_ids": ["model.genesis"]}
            else:
                assert len(calls) == 1
                receipt = json.loads(next(m["content"] for m in reversed(wire) if m.get("role") == "tool"))
                fields = receipt["output"]["proposal_fields"]
                assert fields["iv_workflow_fields"]["changes.steps[].spec.iv_endog"] == "array of column names"
                spec = {"model_family": "iv_2sls", "estimation_engine": "reference", "iv_endog": ["education"],
                        "iv_instruments": ["near_college"], "branches": [{"branch_id": "iv", "outcome": "log_wage",
                        "predictors": ["mother_educ", "experience"], "covariance": "robust"}]}
                name = "run_operation"
                args = {**fields["inspected_address"], "operation_id": "operation.multi_step",
                        "operation_version": "v1", "changes": {"steps": [
                            {"step_id": "fit", "operation_id": "model.genesis", "spec": spec}]},
                        "evidence_refs": [], "expected_effect": [], "risks": []}
            calls.append(name)
            yield ModelStreamEvent.tool_call_delta(request.request_id, {
                "tool_id": name, "tool_call_id": f"call-{len(calls)}", "arguments": args})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    with headless_runtime_scope(adapter_factory=lambda _: ScriptedProposal(), config=_config()), TestClient(
            app, base_url="http://127.0.0.1") as client:
        opened = client.post("/agent/sessions", params={"project_root": str(root)}, json={
            "role": "chain", "chain_id": f"run:{OLS}", "run_id": OLS, "context_packet": {},
            "focus": {"kind": "node", "id": "model:ols_1", "run_id": OLS, "label": "OLS"}})
        opened.raise_for_status()
        start = time.perf_counter()
        turn = asyncio.run(run_headless(root, question, session_id=opened.json()["session_id"],
                                       mode="ask", execution_policy="proposal_only", on_event=lambda _: None))
        elapsed = time.perf_counter() - start
    assert len(turn["pending_proposals"]) == 1 and turn["status"] == "awaiting_approval"
    assert not OperationRecordStore(root / "workbench").list_records()
    return {"elapsed_s": elapsed, "calls": calls, "pending": 1, "executed": 0}


def comparison(root, question, monkeypatch):
    assert all(item in question for item in [OLS, IV, "education"])
    args = {"run_ids": [OLS, IV], "terms": ["education"]}
    evidence = []

    def scripted(bodies):
        if len(bodies) == 1:
            return {"tool_calls": [{"index": 0, "id": "fits", "type": "function", "function": {
                "name": "inspect_project_model_coefficients", "arguments": json.dumps(args)}}]}, "tool_calls"
        assert len(bodies) == 2
        receipt = json.loads(next(m["content"] for m in bodies[-1]["messages"] if m.get("tool_call_id") == "fits"))
        assert receipt["ok"]
        ols, iv = receipt["output"]["models"]
        assert [row["nobs"] for row in (ols, iv)] == [1500, 1500]
        assert [row["coefficients"][0]["estimate"] for row in (ols, iv)] == [0.14096218564234803, 0.08966771278173269]
        first = iv["iv_diagnostics"]["weak_instruments"]
        assert (first["test"], first["reference_distribution"], first["strength_certified"]) == ("wald_chi2", "chi2(1)", False)
        assert first["threshold"] is None and first["first_stage_f"] is None
        assert iv["iv_diagnostics"]["identification"] == "just"
        assert iv["coefficient_inference"]["covariance_estimator"] == "robust"
        evidence.extend([ols, iv])
        return {"content": "Scripted comparison complete."}, "stop"

    _, _, ask = setup(root, monkeypatch, respond=scripted)
    start = time.perf_counter()
    ask(question)
    elapsed = time.perf_counter() - start
    assert len(evidence) == 2
    return {"elapsed_s": elapsed, "mock_requests": 2, "calls": ["inspect_project_model_coefficients"], "models": evidence}


def main(source):
    with tempfile.TemporaryDirectory() as directory, MonkeyPatch.context() as guard:
        base = Path(directory)
        for key in ("WORKBENCH_EGRESS_AUDIT_DIR", "WORKBENCH_AGENT_RECOVERY_DIR"):
            guard.setenv(key, str(base / key))
        root = create_project(base, "replay").root
        subprocess.run(["cp", "-cR", str(source / "runs" / OLS), str(root / "runs" / OLS)], check=True)
        fit = card(root, original_question(source, "373766e2defa42eabbdab61fceac9cf8"))
        compare_root = base / "comparison"
        compare_root.mkdir()
        subprocess.run(["cp", "-cR", str(source / "runs"), str(compare_root / "runs")], check=True)
        pair = comparison(compare_root, original_question(source, "13a277da90ff4e8c88d4982509e542f8"), guard)
        print(json.dumps({"provider": "scripted", "external_requests": 0, "card": fit, "comparison": pair}))


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
