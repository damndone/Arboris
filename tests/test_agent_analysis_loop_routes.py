from __future__ import annotations
from tests.operation_request_fixtures import project_get, project_request, execute_tool
from tests.operation_request_fixtures import node_target, node_conditions
from workbench.http import agent_analysis_routes, agent_route_runtime, agent_route_proposals, agent_operation_routes

import json
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from workbench.analysis_loop.validation import ValidationCheck, ValidationPacket
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.orchestrator import WorkbenchOrchestrator
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.session import JsonlSessionRepository
from workbench.app import app


def _create_session(client: TestClient, project_root: Path) -> str:
    response = project_request(client.post, "/agent/sessions", project_root, {
        "role": "chain",
        "chain_id": "analysis-loop-chain",
        "run_id": "run-source",
        "context_packet": {
            "packet_version": "analysis-loop-context/v1",
            "context_fingerprint": "ctx-source",
        },
    })
    assert response.status_code == 200
    return response.json()["session_id"]


def _source_context() -> dict[str, object]:
    return {
        "run_id": "run-source",
        "status": "completed",
        "model": "ols",
        "covariance": "conventional",
        "primary_target": "coef:treatment",
        "diagnostics": {"recommended_action": "ols.use_clustered_covariance_v1"},
    }


def _validation_packet() -> dict[str, object]:
    check = ValidationCheck(
        check_id="execution_integrity",
        status="pass",
        severity="info",
        expected=True,
        observed=True,
    )
    packet = ValidationPacket(
        status="complete",
        overall_status="passed",
        terminal=True,
        checks=(check,),
        logical_key="validation:test",
        child_run_id="run-child",
        source_run_id="run-source",
        plan_hash="plan:test",
        executed_payload_hash="payload:test",
        artifact_manifest_hash="artifact:test",
        validation_policy_version="validation_policy_v1",
        schema_version="validation_packet_v1",
    )
    return packet.to_dict()


def test_analysis_loop_context_route_is_scoped_and_packet_typed(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()

    with TestClient(app) as client:
        session_id = _create_session(client, project_root)
        response = project_request(
            client.post, f"/agent/sessions/{session_id}/analysis-loop/context", project_root, {
                "scope": "validation",
                "source_context": _source_context(),
                "validation_packet": _validation_packet(),
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "complete"
    assert body["context"]["scope"] == "validation"
    assert body["context"]["status"] == "complete"
    assert body["context"]["packet"]["logical_key"] == "validation:test"
    assert body["registered_actions"][0]["action_id"] == "ols.use_clustered_covariance_v1"


def test_analysis_loop_intent_route_forwards_exact_intent_without_proposal_or_execution(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()

    with TestClient(app) as client:
        session_id = _create_session(client, project_root)
        response = project_request(
            client.post, f"/agent/sessions/{session_id}/analysis-loop/intents", project_root, {
                "intent": {
                    "intent": "rerun",
                    "action_id": "ols.use_clustered_covariance_v1",
                    "cluster_variable": "company_id",
                    "result_id": "coef:treatment",
                },
            },
        )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "accepted"
        assert body["decision"]["intent"] == {
            "kind": "rerun",
            "action_id": "ols.use_clustered_covariance_v1",
            "cluster_variable": "company_id",
            "result_id": "coef:treatment",
        }
        assert "proposal" not in body
        assert "operation" not in body

        proposals = project_get(client, f"/agent/sessions/{session_id}/proposals", project_root)
        assert proposals.status_code == 200
        assert proposals.json()["proposals"] == []


def test_analysis_loop_routes_fail_closed_with_stable_codes(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()

    with TestClient(app) as client:
        session_id = _create_session(client, project_root)
        unsupported_intent = project_request(
            client.post, f"/agent/sessions/{session_id}/analysis-loop/intents", project_root, {
                "intent": {
                    "intent": "rerun",
                    "action_id": "invented.action",
                    "cluster_variable": "company_id",
                },
            },
        )
        assert unsupported_intent.status_code == 200
        assert unsupported_intent.json()["status"] == "rejected"
        assert unsupported_intent.json()["decision"]["rejection"]["code"] == (
            "UNSUPPORTED_ACTION"
        )

        scope_violation = project_request(
            client.post, f"/agent/sessions/{session_id}/analysis-loop/context", project_root, {
                "scope": "inspect",
                "source_context": {**_source_context(), "api_key": "secret"},
            },
        )
        assert scope_violation.status_code == 422
        assert scope_violation.json()["error"]["code"] == (
            "SOURCE_CONTEXT_SCOPE_VIOLATION"
        )

        unsupported_scope = client.post(
            f"/agent/sessions/{session_id}/analysis-loop/context",
            params={"project_root": str(project_root)},
            json={"scope": "execute", "source_context": _source_context()},
        )
        assert unsupported_scope.status_code == 422
        assert unsupported_scope.json()["error"]["code"] == "CONTEXT_SCOPE_UNSUPPORTED"


def test_chain_tool_registry_exposes_typed_analysis_loop_tools_without_mutation(
    tmp_path: Path,
) -> None:
    repository = JsonlSessionRepository(tmp_path)
    events = AgentEventStream(tmp_path)
    repository.create_session("main", chain_id="project", role="main")
    repository.create_session("chain-session", chain_id="chain-a", role="chain")
    agent = AgentCore(repository, events, object(), session_id="chain-session")
    orchestrator = WorkbenchOrchestrator(
        repository,
        events,
        main_session_id="main",
        context_provider=NodeOperationContextProvider(tmp_path),
    )
    orchestrator.register_chain("chain-a", "chain-session", agent)
    registry = orchestrator.tool_registry("chain-a")
    descriptors = {item["tool_id"]: item for item in registry.descriptors()}

    assert descriptors["inspect_analysis_loop_context"]["side_effect"] == "none"
    assert descriptors["submit_analysis_loop_intent"]["side_effect"] == "none"

    result = execute_tool(registry, {
        "tool_id": "submit_analysis_loop_intent",
        "tool_call_id": "call-1",
        "arguments": {
            "intent": {
                "intent": "rerun",
                "action_id": "ols.use_clustered_covariance_v1",
                "cluster_variable": "company_id",
            }
        },
    }, session_id="chain-session")
    assert result.ok is True
    assert result.output["status"] == "accepted"
    assert not (tmp_path / "workbench" / "analysis-packets").exists()


def _source_context_provider():
    class FakeProvider:
        def __init__(self, root: Path) -> None:
            self.project_root = root

        def inspect_node_context(self, request) -> dict[str, object]:
            return {
                "node_hash": "node-hash-source",
                "forest_node_key": "forest:source",
                "context_version": "node-operation-context/v1",
                "context_fingerprint": "ctx:source",
                "active_head_run_id": request.active_head_run_id,
                "owner_resolution": "active_head_contains_node",
            }

        def tool_definitions(self, **_kwargs):
            return []
    return FakeProvider


@pytest.mark.parametrize("policy", ["ask", "deny", "allow", "bad_selector", "conflicting_selector", "no_primary", "discard", "ambiguous", "missing_upload", "moved_head", "nested", "implicit_cluster"])
def test_chain_tool_registry_creates_canonical_analysis_loop_proposal_from_exact_ols_facts(
    tmp_path: Path, policy: str,
) -> None:
    """Agent proposal tooling must enter the typed PlanDiff seam.

    This is the regression for the real DeepSeek run: the generic proposal
    tool used to create a plain model.rerun record, so the child completed
    without ValidationPacket/ComparePacket materialization.  The unified tool must preserve exact-result selection and bind the canonical
    plan before using the common permission decision.
    """

    from test_agent_analysis_loop_resolver import _write_source
    project_root = tmp_path / "project"
    project_root.mkdir()
    _write_source(project_root)
    result = json.loads(
        (project_root / "runs" / "run-source" / "model_results" / "ols_1.json").read_text()
    )
    result["primary_estimand"] = {
        "result_id": result["stable_result_ids"][0],
        "role": "primary",
    }
    if policy == "no_primary":
        result.pop("primary_estimand")
    if policy == "conflicting_selector":
        assert len(result["stable_result_ids"]) >= 2
        assert result["stable_result_ids"][-1] != result["stable_result_ids"][0]
    (project_root / "runs" / "run-source" / "model_results" / "ols_1.json").write_text(
        json.dumps(result)
    )

    FakeProvider = _source_context_provider()

    repository = JsonlSessionRepository(project_root / "workbench")
    repository.create_session("main", chain_id="project", role="main")
    repository.create_session("chain-session", chain_id="chain-a", role="chain")
    events = AgentEventStream(project_root / "workbench")
    agent = AgentCore(repository, events, object(), session_id="chain-session")
    orchestrator = WorkbenchOrchestrator(
        repository,
        events,
        main_session_id="main",
        context_provider=FakeProvider(project_root),
    )
    orchestrator.register_chain("chain-a", "chain-session", agent)
    registry = orchestrator.tool_registry("chain-a")
    descriptors = {item["tool_id"]: item for item in registry.descriptors()}

    assert "propose_analysis_loop" not in descriptors
    assert descriptors["run_operation"]["side_effect"] == "proposal"
    from workbench.agent.permissions import Rules, Rule, PermissionClass
    from types import SimpleNamespace
    dispatched = []

    async def runner(proposal, actor):
        dispatched.append(proposal)
        return SimpleNamespace(record_id="record-test", status="completed", error=None)

    if policy == "deny":
        orchestrator.permission_rules = Rules(deny=(Rule(PermissionClass.DERIVE),))
    elif policy == "allow":
        orchestrator.execution_mode = "auto"
        orchestrator.plan_scope = {"in_plan": True, "named": True, "allowed_classes": ["derive"]}
        orchestrator.read_only_runner = runner
    exact_call = {
        "tool_id": "run_operation", "tool_call_id": "call-analysis-loop",
        "arguments": {
            "operation_id": "model.rerun", "target": {
                "run_id": "run-source", "node_ref": "model:ols_1", "node_hash": "model-guess",
                "forest_node_key": "forest-guess",
                "result_id": ("missing-result" if policy == "bad_selector" else
                    result["stable_result_ids"][-1] if policy == "conflicting_selector" else result["stable_result_ids"][0])},
            "preconditions": node_conditions(
                "node-operation-context/v1", "model-guess", "run-source", "model-guess",
            ),
            "changes": {"covariance": {"old": "unadjusted", "new": "clustered"},
                "entity_col": {"old": None, "new": "company_id"}},
            "evidence_refs": [], "expected_effect": ["Change covariance."], "risks": ["Cluster count matters."]},
    }
    changes = exact_call["arguments"]["changes"]
    if policy in {"nested", "implicit_cluster"}:
        if policy == "implicit_cluster":
            exact_call["arguments"]["target"].pop("result_id")
        saved_path = project_root / "runs" / "run-source" / "run_inputs.json"
        saved = json.loads(saved_path.read_text())
        saved["form"]["entity_col"] = "company_id"
        saved_path.write_text(json.dumps(saved))
        exact_call["arguments"]["changes"] = {"model_options": {"covariance": "clustered"}}
    if policy == "missing_upload":
        run = project_root / "runs" / "run-source"
        sha = json.loads((run / "run_inputs.json").read_text())["upload"]["sha256"]
        (project_root / "data" / "uploads" / sha).rename(run / "original.csv")
    if policy == "discard":
        changes["model_options"] = {"covariance": "robust"}
    elif policy == "ambiguous":
        changes["cluster_variable"] = "company_id"
        changes["entity_col"] = "x"
    if policy == "moved_head":
        original = orchestrator.context_provider.inspect_node_context
        orchestrator.context_provider.inspect_node_context = lambda req: dict(original(req), active_head_run_id="moved")
    exact = execute_tool(registry, exact_call, session_id="chain-session")
    if policy == "moved_head":
        assert not exact.ok and "ACTIVE_HEAD_MISMATCH" in str(exact.error_details)
        assert not list((repository.root / "proposals").glob("*.jsonl"))
        return

    if policy in {"discard", "ambiguous", "missing_upload"}:
        assert not exact.ok
        reason = {"missing_upload": "MODEL_RERUN_SOURCE_UNAVAILABLE", "discard": "model_options",
                  "ambiguous": "cluster_variable"}[policy]
        assert reason in str(exact.error_details)
        assert dispatched == [] and not list((repository.root / "proposals").glob("*.jsonl"))
        return

    if policy in {"bad_selector", "conflicting_selector"}:
        assert exact.ok is False
        assert exact.output["code"] in {"ANALYSIS_TARGET_UNKNOWN", "ANALYSIS_TARGET_CONFLICT"}
        assert dispatched == []
        assert orchestrator.operation_store.list_records() == []
        assert not list((repository.root / "proposals").glob("*.jsonl"))
        return
    assert exact.ok, exact.error
    if policy == "deny":
        assert exact.output["denied"] is True
        assert "requires_confirmation" not in exact.output
        assert dispatched == []
        assert orchestrator.operation_store.list_records() == []
        return
    if policy == "allow":
        assert exact.output["executed"] is True
        assert exact.output["analysis_loop"]["status"] == "completed"
        assert len(dispatched) == 1
        assert dispatched[0].preconditions["analysis_loop"]
        return
    assert exact.output["requires_confirmation"] is True
    assert exact.output["proposal"]["preconditions"]["analysis_loop"]
    assert exact.output["plan_diff"]["product_patch"] == {
        "covariance": "clustered",
        "cluster_variable": "company_id",
    }
    assert exact.output["plan_diff"]["wire_patch"] == {
        "covariance": "clustered",
        "entity_col": "company_id",
    }

    if policy == "no_primary":
        return
    generic = execute_tool(registry, {
        "tool_id": "run_operation",
        "tool_call_id": "call-generic-analysis-loop",
        "arguments": {
            "operation_id": "model.rerun",
            "operation_version": "v1",
            "target": node_target("run-source", "model:ols_1", "model-guess", "forest-guess"),
            "preconditions": node_conditions(
                "node-operation-context/v1", "model-guess", "run-source", "model-guess",
            ),
            "changes": {
                "covariance": {"old": "robust", "new": "clustered"},
                "entity_col": {"old": None, "new": "company_id"},
            },
            "evidence_refs": ["diagnostic:PANEL_POOLED_MODEL"],
            "expected_effect": ["standard errors change"],
            "risks": ["cluster count matters"],
        },
    }, session_id="chain-session")

    assert generic.ok is True
    assert generic.output["proposal"]["preconditions"]["analysis_loop"]
    assert generic.output["proposal"]["preconditions"]["rerun_input_fingerprint"]
    assert generic.output["analysis_loop"]["source"]["covariance"] == "unadjusted"
    assert generic.output["analysis_loop"]["plan_diff"]["wire_patch"] == {
        "covariance": "clustered",
        "entity_col": "company_id",
    }


def _clustered_proposal(client, tmp_path, monkeypatch):
    from test_agent_analysis_loop_resolver import _write_source

    project_root = tmp_path / "project"
    project_root.mkdir()
    _write_source(project_root)
    result = json.loads(
        (project_root / "runs" / "run-source" / "model_results" / "ols_1.json").read_text()
    )

    FakeProvider = _source_context_provider()

    monkeypatch.setattr(agent_analysis_routes, "NodeOperationContextProvider", FakeProvider)
    monkeypatch.setattr(agent_route_proposals, "NodeOperationContextProvider", FakeProvider)
    monkeypatch.setattr(agent_operation_routes, "NodeOperationContextProvider", FakeProvider)
    session_id = _create_session(client, project_root)
    response = project_request(
        client.post, f"/agent/sessions/{session_id}/analysis-loop/proposals", project_root, {
            "source_run_id": "run-source",
            "source_node_ref": "model:ols_1",
            "active_head_run_id": "run-source",
            "cluster_variable": "company_id",
            "result_id": result["stable_result_ids"][0],
        },
    )
    return project_root, session_id, response


def test_analysis_loop_proposal_route_resolves_persisted_source_without_execution(
    tmp_path: Path,
    monkeypatch,
) -> None:
    def no_provider(*args, **kwargs):
        raise AssertionError("Manual analysis loop must not construct a provider")

    monkeypatch.setattr(agent_route_runtime, "OpenAICompatibleModelAdapter", no_provider)
    with TestClient(app) as client:
        project_root, session_id, response = _clustered_proposal(client, tmp_path, monkeypatch)

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "pending"
        assert body["proposal"]["status"] == "pending"
        assert body["proposal"]["changes"] == {
            "covariance": "clustered",
            "entity_col": "company_id",
        }
        assert body["plan_diff"]["wire_patch"] == {
            "covariance": "clustered",
            "entity_col": "company_id",
        }
        assert body["proposal"]["preconditions"]["confirmed_payload_hash"]
        assert body["proposal"]["preconditions"]["rerun_input_fingerprint"]
        assert body["timings_ms"]["node_operation_context_ms"] >= 0
        assert body["timings_ms"]["plan_diff_ms"] >= 0

        proposals = project_get(client, f"/agent/sessions/{session_id}/proposals", project_root)
        assert proposals.status_code == 200
        assert len(proposals.json()["proposals"]) == 1
        assert not (project_root / "workbench" / "operations").exists()


@pytest.mark.parametrize("tampered", ["canonical_payload", "source"])
def test_analysis_loop_confirmation_rejects_tampered_canonical_payload(
    tampered,
    tmp_path: Path,
    monkeypatch,
) -> None:
    with TestClient(app) as client:
        project_root, session_id, created = _clustered_proposal(client, tmp_path, monkeypatch)
        assert created.status_code == 200
        proposal = created.json()["proposal"]
        if tampered == "source":
            from workbench.lineage.upload_store import store_upload_bytes
            inputs_path = project_root / "runs" / "run-source" / "run_inputs.json"
            inputs = json.loads(inputs_path.read_text())
            inputs["upload"]["sha256"] = store_upload_bytes(project_root, b"y,x\n3,2\n", filename="input.csv")
            inputs_path.write_text(json.dumps(inputs))
        confirmed = client.post(
            f"/agent/sessions/{session_id}/proposals/{proposal['proposal_id']}/confirm",
            params={"project_root": str(project_root)},
            json={
                "revision": proposal["revision"],
                "fingerprint": proposal["fingerprint"],
                "active_head_run_id": "run-source",
                "confirmed_payload_hash": "tampered" if tampered == "canonical_payload" else proposal["preconditions"]["confirmed_payload_hash"],
            },
        )

    assert confirmed.status_code == 409
    assert confirmed.json()["error"]["code"] == ("CONFIRMED_PAYLOAD_MISMATCH" if tampered == "canonical_payload" else "AGENT_PROPOSAL_STALE")
    assert not list((project_root / "workbench" / "operations").glob("*.jsonl"))


def test_analysis_loop_packet_route_returns_bounded_source_facts_without_building_packets(
    tmp_path: Path,
) -> None:
    from test_agent_analysis_loop_resolver import _write_source

    project_root = tmp_path / "project"
    project_root.mkdir()
    _write_source(project_root)

    with TestClient(app) as client:
        response = project_get(client, "/analysis-loop/packets/run-source", project_root)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "absent"
    assert body["run"]["run_id"] == "run-source"
    assert body["run"]["model"] == "ols"
    assert body["run"]["contract_version"] == "ols_result_contract_v1"
    assert body["run"]["covariance"] == "unadjusted"
    assert body["packet"] is None
    assert body["children"] == []
    assert not (project_root / "workbench" / "analysis-packets").exists()


def test_analysis_loop_packet_route_fails_closed_for_missing_run(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()

    with TestClient(app) as client:
        response = project_get(client, "/analysis-loop/packets/missing-run", project_root)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "ANALYSIS_LOOP_RUN_NOT_FOUND"


def test_analysis_loop_packet_route_resolves_parent_for_legacy_rerun_without_packets(
    tmp_path: Path,
) -> None:
    from test_agent_analysis_loop_observation import _write_run

    project_root = tmp_path / "project"
    project_root.mkdir()
    frame = pd.DataFrame(
        {
            "y": [1.0, 2.0, 1.5, 3.0, 2.5, 4.0],
            "x": [0.0, 1.0, 0.5, 2.0, 1.5, 3.0],
            "company_id": ["a", "a", "b", "b", "c", "c"],
        }
    )
    _write_run(project_root, "run-source", frame, covariance="unadjusted")
    _write_run(
        project_root,
        "run-child",
        frame,
        covariance="clustered",
        rerun_of="run-source",
    )

    with TestClient(app) as client:
        response = project_get(client, "/analysis-loop/packets/run-child", project_root)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "absent"
    assert body["source_run"]["run_id"] == "run-source"
    assert body["source_run"]["covariance"] == "unadjusted"
    assert body["packet"] is None


def test_analysis_loop_packet_route_reads_immutable_child_packets_and_source_facts(
    tmp_path: Path,
) -> None:
    from test_agent_analysis_loop_observation import _write_run
    from workbench.analysis_loop.observation import build_and_store_analysis_loop_packets
    from workbench.analysis_loop.plan import build_plan_diff
    from workbench.analysis_loop.resolver import (
        resolve_analysis_loop_inputs,
        resolve_analysis_loop_run,
    )
    from workbench.analysis_loop.storage import (
        ComparePacketStore,
        PlanDiffStore,
        ValidationPacketStore,
    )

    project_root = tmp_path / "project"
    project_root.mkdir()
    frame = pd.DataFrame(
        {
            "y": [1.0, 2.0, 1.5, 3.0, 2.5, 4.0],
            "x": [0.0, 1.0, 0.5, 2.0, 1.5, 3.0],
            "company_id": ["a", "a", "b", "b", "c", "c"],
        }
    )
    source_result = _write_run(project_root, "run-source", frame, covariance="unadjusted")
    _write_run(
        project_root,
        "run-child",
        frame,
        covariance="clustered",
        rerun_of="run-source",
        workbench_context={
            "confirmed_payload_hash": "payload-hash-1",
        },
    )
    resolved = resolve_analysis_loop_inputs(
        project_root,
        run_id="run-source",
        cluster_variable="company_id",
    )
    plan = build_plan_diff(
        source=resolved.source,
        intent={
            "action_id": "ols.use_clustered_covariance_v1",
            "patch": {"covariance": "clustered", "cluster_variable": "company_id"},
        },
        requested_result_id=source_result["stable_result_ids"][0],
        cluster_values=resolved.cluster_values,
        model_row_ids=resolved.model_row_ids,
        source_context_fingerprint="ctx:source-v1",
        source_identity={"run_id": "run-source"},
    )
    PlanDiffStore(project_root / "workbench").persist_terminal_plan(plan)
    build_and_store_analysis_loop_packets(
        source=resolved.source,
        source_run=resolve_analysis_loop_run(project_root, run_id="run-source", require_result=True),
        child_run=resolve_analysis_loop_run(project_root, run_id="run-child"),
        plan=plan,
        execution_evidence={
            "confirmed_payload_hash": "payload-hash-1",
            "executed_payload_hash": "payload-hash-1",
            "executed_plan_hash": plan.plan_hash,
            "executed_canonical_patch_hash": plan.canonical_patch_hash,
            "effect_status": "committed",
            "projection_status": "complete",
            "child_terminal": True,
        },
        validation_store=ValidationPacketStore(project_root / "workbench"),
        compare_store=ComparePacketStore(project_root / "workbench"),
    )

    with TestClient(app) as client:
        response = project_get(client, "/analysis-loop/packets/run-child", project_root)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "complete"
    assert body["run"]["run_id"] == "run-child"
    assert body["source_run"]["run_id"] == "run-source"
    assert body["packet"]["validation_packet"]["status"] == "complete"
    assert body["packet"]["compare_packet"]["source_run_id"] == "run-source"
    assert body["packet"]["plan_diff"]["plan_hash"] == plan.plan_hash


def test_clustered_proposal_never_discards_overrides_or_conflicting_aliases(tmp_path):
    from workbench.agent.operation_handlers.proposal_arguments import _clustered_analysis_loop_intent as field
    from workbench.agent.tools import ToolVisibleError
    from workbench.services.rerun_service import RerunSource

    source = RerunSource(tmp_path, "panel")
    parent = tmp_path / "runs" / "panel"
    parent.mkdir(parents=True)
    (parent / "run_inputs.json").write_text(json.dumps({"form": {"model_type": "panel_ols", "entity_col": "firm"}}))
    for edits in ({"covariance": "clustered"}, {"model_options": {"covariance": "clustered"}}):
        assert field({"changes": edits}, source) is None, "Use the panel model's own covariance contract"
    patch = {"covariance": "clustered", "cluster_variable": "site"}
    assert field({"changes": patch}) == "site"
    for extra in ({"entity_col": "different"}, {"labels": {}}, {"model_options": {}}):
        with pytest.raises(ToolVisibleError, match="cluster"):
            field({"changes": {**patch, **extra}})


def test_exact_result_selector_cannot_be_ignored_by_an_ordinary_rerun(tmp_path):
    from tests.test_agent_proposal_operations import make_orchestrator, proposal_kwargs

    orchestrator = make_orchestrator(tmp_path)
    arguments = {k: v for k, v in proposal_kwargs().items() if k not in {"chain_id", "command_id"}}
    arguments["target"] = {**arguments["target"], "result_id": "explicit-result"}
    result = execute_tool(orchestrator.tool_registry("chain-a"),
        {"tool_id": "run_operation", "tool_call_id": "ordinary-rerun", "arguments": arguments},
        session_id="chain-session")
    assert not result.ok
    assert "only supported for the clustered OLS Analysis Loop" in str(result.error_details)
    assert not list(orchestrator.proposal_store.proposals_dir.glob("*.jsonl"))
    assert orchestrator.operation_store.list_records() == []
