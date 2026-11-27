"""Ask drill binary_logit.specific.r1, first failed confirmed operation."""

import asyncio
import json
from datetime import datetime, timezone

import pytest

from tests.test_agent_owned_operation_completion import _wait_idle
from tests.test_agent_plan_preflight import fixture
from tests.test_agent_workflow_integration import IdleAdapter
from workbench.agent.chains import ChainStore
from workbench.agent.completion import _Products
from workbench.agent.context_tools import InspectNodeContextRequest
from workbench.agent.core import AgentCore
from workbench.agent.operation_outcome import produced_run
from workbench.events import get_event_manager
from workbench.http.agent_operation_routes import _run_read_only_proposal
from workbench.services import run_service


@pytest.mark.parametrize("family,historical_owner", [
    ("logit", "20261120_155255_547207_fa70f802"),
    ("probit", "20261120_155512_614178_9939247a"),
])
def test_binary_logit_specific_r1_confirmed_rerun_then_confirmed_margins(fixture, family, historical_owner):
    root = fixture.project_root
    orchestrator = fixture.orchestrator
    assert get_event_manager().try_acquire_slot()
    parent = run_service._submit_run(root, form={"mode": "auto", "model_type": "ols", "y": "event", "x": "wage"},
        upload_bytes=(root / "runs" / fixture.run_id / "data.csv").read_bytes(), upload_filename="binary.csv",
        started_at=datetime.now(timezone.utc).isoformat())["run_id"]
    asyncio.run(_wait_idle(parent))
    assert json.loads((root / "runs" / parent / "run_manifest.json").read_text())["status"] == "completed"
    session, chain = "binary-ask", "binary-chain"
    fixture.repository.create_session(session, chain_id=chain, role="chain")
    orchestrator.register_chain(chain, session, AgentCore(fixture.repository, orchestrator.events,
                                                         IdleAdapter(), session_id=session))
    ChainStore(fixture.repository.root).create_root(chain_id=chain, run_family_id="binary-family",
        active_head_run_id=parent, agent_session_id=session)
    orchestrator.execution_mode = "ask"
    orchestrator.execution_policy = "proposal_only"

    def confirm(operation_id, node, changes, call_id):
        before = orchestrator.operation_store.list_records()
        snapshot = orchestrator.context_provider.inspect_node_context(InspectNodeContextRequest(
            request_id=call_id, owner_run_id=parent, op_node_id=node, active_head_run_id=parent))
        result = asyncio.run(orchestrator.tool_registry(chain).execute({
            "tool_id": "run_operation", "tool_call_id": call_id, "arguments": {
                "operation_id": operation_id, "operation_version": "v1",
                "target": {"run_id": parent, "node_ref": node},
                "preconditions": {key: snapshot[key] for key in (
                    "active_head_run_id", "context_version", "context_fingerprint", "owner_resolution")}, "changes": changes,
                "evidence_refs": [node], "expected_effect": [], "risks": [],
            }}, session_id=session))
        assert result.ok and result.output["requires_confirmation"], result
        assert orchestrator.operation_store.list_records() == before
        proposal = orchestrator.proposal_store.latest_revision(result.output["proposal"]["proposal_id"])
        receipt = asyncio.run(_run_read_only_proposal(root, orchestrator, proposal, "user"))
        assert receipt.actor_type == "user" and receipt.proposal_id == proposal.proposal_id
        return receipt

    fit = confirm("model.rerun", "model:ols_1", {"model_type": family}, "fit")
    assert fit.status == "completed", fit.error
    fresh = produced_run(fit.to_dict())
    assert fresh and (root / "runs" / fresh / "model_results" / f"{family}_1.json").is_file()

    def margins(owner, call):
        return confirm("postestimation.margins", "stage:cleaned", {
            "model_ref": f"model:{family}_1", "model_run_id": owner, "variables": ["wage"]}, call)

    failed = margins(historical_owner, "historical-owner")
    assert failed.operation_id == "operation.multi_step" and failed.status == "failed"
    assert f"run {historical_owner} does not exist in this project" in str(failed.error)
    valid = margins(fresh, "current-owner")
    assert valid.status == "completed", valid.error
    child, = [r for r in orchestrator.operation_store.list_records()
              if r.workflow_step_id and r.status == "completed"]
    assert child.operation_id == "postestimation.margins"
    artifact_id, = child.outputs["artifact_ids"]
    result = _Products(root).load({"run_id": parent, "artifact_id": artifact_id}).payload
    assert result["source"]["model_run_id"] == fresh
    assert result["source"]["model_artifact_id"] == f"{family}_1"
    assert result["result"]["model_run_id"] == fresh
