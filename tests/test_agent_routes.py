from __future__ import annotations
from tests.operation_request_fixtures import (
    assert_status, project_get,
    fetch_run, node_conditions, node_target, post_csv_run, project_request, tool_event,
)
from workbench.http import agent_route_context, agent_route_runtime, agent_routes, agent_turn_routes

import json
from collections.abc import AsyncIterator
from pathlib import Path
from shutil import copytree

import pytest
from fastapi.testclient import TestClient

from workbench.agent.model import ModelRequest, ModelStreamEvent
from workbench.agent.proposals import ProposalStore
from workbench.agent.session import JsonlSessionRepository
from workbench.app import app
from workbench.llm.config import LLMConfig
from workbench.lineage.node_write_validation import (
    build_rerun_operation_context,
    compute_context_fingerprint,
    NodeWriteOperationRequestV1,
)
from workbench.agent.chains import ChainStore
from workbench.projects import create_project


class FakeAgentAdapter:
    instances: list["FakeAgentAdapter"] = []

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self.requests: list[ModelRequest] = []
        self.instances.append(self)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        yield ModelStreamEvent.text_delta(request.request_id, "已读取当前分析上下文。")
        yield ModelStreamEvent.done(request.request_id)


def _config() -> LLMConfig:
    return LLMConfig(
        base_url="https://api.example.test",
        api_key="test-key",
        model="test-model",
        context_window_tokens=32_000,
        provider_id="test-provider",
        provider_name="Test provider",
        source="local",
    )


def _context_packet() -> dict[str, object]:
    return {
        "packet_version": "ask-ai-context/v1",
        "context_fingerprint": "fp-agent-1",
        "selection": {"forest_node_key": "node:ols"},
        "response_guardrails": {
            "advisory_text_only": True,
            "graph_mutations_allowed": False,
        },
    }


def _confirm(client, root, session, proposal, head, **grants):
    fields = proposal if isinstance(proposal, dict) else vars(proposal)
    return project_request(client.post, f"/agent/sessions/{session}/proposals/{fields['proposal_id']}/confirm", root, {
        "revision": fields["revision"], "fingerprint": fields["fingerprint"], "active_head_run_id": head, **grants,
    })


def _create_chain(client, project_root, run_id="run-a"):
    return project_request(client.post, "/agent/sessions", project_root, {
        "role": "chain",
        "chain_id": "chain-a",
        "run_id": run_id,
        "context_packet": _context_packet(),
    })


def _project_with_run(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    _write_inspectable_run(project_root)
    return project_root


def _empty_project(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    return project_root


def _configure_adapter(monkeypatch):
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    monkeypatch.setattr(agent_route_runtime, "OpenAICompatibleModelAdapter", FakeAgentAdapter)


def test_chain_protocol_uses_notebook_receipt_evidence_directly() -> None:
    """Receipt projections are final bounded evidence, not operation records."""
    from workbench.http.agent_routes import CHAIN_AGENT_PROTOCOL

    assert "inspect_notebook_workflow_results" in CHAIN_AGENT_PROTOCOL
    assert "cite its returned post_estimation_evidence directly" in CHAIN_AGENT_PROTOCOL
    assert "never call inspect_operation_artifact for those ids" in CHAIN_AGENT_PROTOCOL


def test_agent_session_turn_is_durable_and_replayable(
    tmp_path: Path,
    monkeypatch,
) -> None:
    FakeAgentAdapter.instances.clear()
    _configure_adapter(monkeypatch)
    project_root = _empty_project(tmp_path)

    with TestClient(app) as client:
        created = _create_chain(client, project_root)
        assert created.status_code == 200
        session = created.json()
        assert session["role"] == "chain"
        assert session["context_fingerprint"] == "fp-agent-1"
        session_id = session["session_id"]

        turn = project_request(
            client.post, f"/agent/sessions/{session_id}/turns", project_root, {"question": "检查当前模型有什么风险？"})
        assert turn.status_code == 200
        assert turn.json()["assistant"]["content"] == "已读取当前分析上下文。"
        assert turn.json()["status"] == "idle"
        assert turn.json()["session"]["status"] == turn.json()["status"]

        loaded = project_get(client, f"/agent/sessions/{session_id}", project_root)
        assert loaded.status_code == 200
        assert [item["role"] for item in loaded.json()["messages"]] == [
            "user",
            "assistant",
        ]
        contexts = [message for message in FakeAgentAdapter.instances[-1].requests[0].messages
                    if message.get("name") == "workbench_context"]
        assert len(contexts) == 1
        assert "fp-agent-1" in contexts[0]["content"]

        events = project_get(client, f"/agent/sessions/{session_id}/events", project_root)
        assert events.status_code == 200
        assert {event["event_type"] for event in events.json()["events"]} >= {
            "session_created",
            "message_end",
        }

        from workbench.repository import session_events
        decoded = []
        original = session_events._decode
        monkeypatch.setattr(session_events, "_decode", lambda row, name: decoded.append(len(row)) or original(row, name))
        cursor = events.json()["events"][-1]["seq"]
        for _ in range(3):
            tail = project_get(client, f"/agent/sessions/{session_id}/events", project_root, after_seq=cursor)
            assert tail.json() == {"events": []}
        assert not decoded, f"Reuse the validated index across HTTP requests, read {len(decoded)} rows"

        # Design §10.1: Agent metadata lives under the project's workbench/
        # namespace, never at the project root next to runs/ and data/.
        assert (project_root / "workbench" / "agent-sessions" / f"{session_id}.jsonl").is_file()
        assert (project_root / "workbench" / "agent-events" / f"{session_id}.jsonl").is_file()
        assert not (project_root / "agent-sessions").exists()
        assert not (project_root / "agent-events").exists()


def _canonical_session_packet(project_root, packet):
    with TestClient(app) as client:
        created = project_request(client.post, "/agent/sessions", project_root, {
            "role": "chain",
            "chain_id": "chain-a",
            "run_id": "run-b",
            "context_packet": packet,
        })

    assert_status(created, 200)
    assert created.json()["context_fingerprint"] != "client-preview-fingerprint"
    session_id = created.json()["session_id"]
    entries = [
        json.loads(line)
        for line in (project_root / "workbench" / "agent-sessions" / f"{session_id}.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    context_entry = next(
        entry for entry in entries if entry["payload"].get("message_type") == "agent_context"
    )
    canonical_packet = json.loads(context_entry["payload"]["content"].split("\n", 1)[1])

    assert canonical_packet["ownership"]["active_head_run_id"] == "run-b"
    return canonical_packet


def test_chain_session_canonicalizes_client_head_against_durable_chain(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A selected historical node keeps its owner while Chain head is server-owned."""

    project_root = _project_with_run(tmp_path)
    copytree(project_root / "runs" / "run-a", project_root / "runs" / "run-b")
    ChainStore(project_root / "workbench").create_root(
        chain_id="chain-a",
        run_family_id="legacy-family:run-a",
        active_head_run_id="run-b",
        agent_session_id="existing-chain-session",
    )

    packet = _context_packet()
    packet["node_summary"] = {"params": {"covariance": "robust", "x": ["x1"]}}
    # The persisted kernel reader has its own owner validation; this test
    # exercises the HTTP projection of its result into initial Agent context.
    monkeypatch.setattr("workbench.agent.context_tools_support.node_tools._executed_covariance", lambda root, model_id: "nonrobust")
    packet.update(
        {
            "context_fingerprint": "client-preview-fingerprint",
            "selection": {
                "forest_node_key": "hash-a::model:ols_1",
                "node_hash": "hash-a",
            },
            "operation_target": {
                "owner_run_id": "run-a",
                "op_node_id": "model:ols_1",
                "node_hash": "hash-a",
                "node_state": "materialized",
            },
            "ownership": {
                "active_head_run_id": "run-a",
                "owner_run_id": "run-a",
                "owner_resolution": "active_head_contains_node",
                "candidate_run_ids": ["run-a"],
                "shared_by_run_ids": ["run-a"],
            },
        }
    )

    canonical_packet = _canonical_session_packet(project_root, packet)
    assert canonical_packet["ownership"]["owner_run_id"] == "run-a"
    assert canonical_packet["ownership"]["owner_resolution"] == "selected_run_hint"
    assert canonical_packet["operation_target"]["owner_run_id"] == "run-a"
    assert canonical_packet["context_fingerprint"] != "client-preview-fingerprint"
    assert canonical_packet["node_summary"]["params"] == {"x": ["x1"]}
    assert canonical_packet["node_summary"]["covariance_executed"] == "nonrobust"
    assert any(
        "durable Chain active head" in warning
        for warning in canonical_packet["context_diagnostics"]["warnings"]
    )


def test_chain_session_rebuilds_minimal_forest_selection_context(
    tmp_path: Path,
) -> None:
    """The legacy surface must not make a Chain Agent guess node identity."""

    project_root = _project_with_run(tmp_path)
    copytree(project_root / "runs" / "run-a", project_root / "runs" / "run-b")
    ChainStore(project_root / "workbench").create_root(
        chain_id="chain-a",
        run_family_id="legacy-family:run-a",
        active_head_run_id="run-b",
        agent_session_id="existing-chain-session",
    )

    packet = _context_packet()
    packet.update(
        {
            "context_fingerprint": "client-preview-fingerprint",
            "selection": {"forest_node_key": "hash-a::model:ols_1"},
        }
    )

    canonical_packet = _canonical_session_packet(project_root, packet)
    assert canonical_packet["ownership"]["owner_run_id"] == "run-b"
    assert canonical_packet["operation_target"] == {
        "owner_run_id": "run-b",
        "op_node_id": "model:ols_1",
        "node_hash": "hash-a",
    }


def test_agent_turn_abort_rejects_when_the_session_has_no_active_turn(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Stop is explicit: it must never pretend to cancel an idle session."""

    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    project_root = _empty_project(tmp_path)

    with TestClient(app) as client:
        created = _create_chain(client, project_root)
        assert created.status_code == 200

        stopped = client.post(
            f"/agent/sessions/{created.json()['session_id']}/abort",
            params={"project_root": str(project_root)},
        )

    assert stopped.status_code == 409
    assert stopped.json()["error"]["code"] == "AGENT_TURN_NOT_ACTIVE"


def test_agent_turn_abort_targets_only_the_live_session_turn(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """The stop route forwards cancellation to the exact live AgentCore."""

    class ActiveAgent:
        aborted = False

        async def abort(self) -> None:
            self.aborted = True

    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    project_root = _empty_project(tmp_path)
    live = ActiveAgent()

    with TestClient(app) as client:
        created = _create_chain(client, project_root)
        assert created.status_code == 200
        session_id = created.json()["session_id"]
        monkeypatch.setitem(
            agent_routes._ACTIVE_TURNS,
            agent_routes._active_turn_key(project_root, session_id),
            live,
        )

        stopped = client.post(
            f"/agent/sessions/{session_id}/abort",
            params={"project_root": str(project_root)},
        )

    assert stopped.status_code == 200
    assert stopped.json()["status"] == "cancelling"
    assert live.aborted is True


def test_chain_turn_receives_structured_proposal_protocol(
    tmp_path: Path,
    monkeypatch,
) -> None:
    FakeAgentAdapter.instances.clear()
    _configure_adapter(monkeypatch)
    project_root = _empty_project(tmp_path)

    with TestClient(app) as client:
        created = _create_chain(client, project_root)
        assert created.status_code == 200
        session_id = created.json()["session_id"]

        turn = client.post(
            f"/agent/sessions/{session_id}/turns",
            params={"project_root": str(project_root)},
            json={"question": "如果需要修改，请提出结构化 proposal。"},
        )
        assert turn.status_code == 200

    first_request = FakeAgentAdapter.instances[-1].requests[0]
    protocol_messages = [
        message
        for message in first_request.messages
        if message.get("name") == "workbench_agent_protocol"
    ]
    assert len(protocol_messages) == 1
    protocol = protocol_messages[0]["content"]
    assert "must call run_operation" in protocol
    assert "does not execute" in protocol
    assert "description does not execute a result" in protocol
    assert "model.joint_f_test" in protocol
    assert "model.quadratic_stationary_point" in protocol
    assert "stationary_point_within_observed_range" in protocol


def test_agent_session_rejects_oversized_context_and_unknown_session(tmp_path: Path) -> None:
    project_root = _empty_project(tmp_path)
    with TestClient(app) as client:
        oversized = project_request(
            client.post, "/agent/sessions", project_root, {"context_packet": {"payload": "x" * 25_000}})
        assert oversized.status_code == 422
        assert oversized.json()["error"]["code"] == "AGENT_CONTEXT_TOO_LARGE"

        missing = project_get(client, "/agent/sessions/not-a-real-session", project_root)
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "AGENT_SESSION_NOT_FOUND"


def test_agent_session_never_returns_provider_secret(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    project_root = _empty_project(tmp_path)
    with TestClient(app) as client:
        response = project_request(
            client.post, "/agent/sessions", project_root, {"context_packet": _context_packet()})
    assert response.status_code == 200
    assert "test-key" not in json.dumps(response.json())


@pytest.fixture
def rerun(tmp_path):
    from test_agent_navigation import build_confirmed_rerun_fixture

    return build_confirmed_rerun_fixture(tmp_path)


def _session_read(rerun, suffix="", **query):
    with TestClient(app) as client:
        return client.get(f"/agent/sessions/{rerun.chain_session_id}{suffix}",
                          params={"project_root": str(rerun.project_root), **query})


@pytest.mark.parametrize("latest", ["old", "new", None])
def test_session_page_uses_one_branch_and_its_current_context(rerun, monkeypatch, latest):
    from workbench.agent.compaction import estimate_messages_tokens
    from workbench.agent.context import ContextBuilder

    repo, session = rerun.repository, rerun.chain_session_id
    for name, value in (("workbench_context", "old"), ("workbench_context", latest), ("other", "unrelated")):
        repo.append(session, "custom_message", {"name": name, "message_type": "agent_context",
                    "content": f"data {value}", "metadata": {"context_fingerprint": value}})
    repo.append(session, "tool_intent", {"name": "workbench_global_agent_protocol",
                "tool_call": {"tool_call_id": "background"}})
    repo.append(session, "tool_receipt", {"content": "never in transcript"})
    expected = ContextBuilder(repo).build(session)
    reads = []
    get_branch = JsonlSessionRepository.get_branch

    def observe(self, key, **kwargs):
        reads.append((key, kwargs.get("payload_entry_types")))
        return get_branch(self, key, **kwargs)

    monkeypatch.setattr(JsonlSessionRepository, "get_branch", observe)
    response = _session_read(rerun)
    assert_status(response, 200)
    page = response.json()
    assert page["context_fingerprint"] == latest, "Use the latest Workbench context even if its fingerprint is absent"
    assert page["context"]["estimated_tokens"] == estimate_messages_tokens(expected.messages)
    assert reads == [(session, {"message", "custom_message", "compaction", "tool_intent", "chart_appearance"})]
    assert "never in transcript" not in response.text


def test_get_session_projection_returns_typed_links(rerun) -> None:
    response = _session_read(rerun, "/projection")

    assert response.status_code == 200
    body = response.json()
    assert body["projection"]["subject"]["kind"] == "agent_session"
    assert any(
        link["href"].get("operation_record_id") == rerun.record_id
        for link in body["projection"]["links"]
    )
    child_run_link = next(
        link
        for link in body["projection"]["links"]
        if link["kind"] == "run" and link["id"] == rerun.child_run_id
    )
    # A child run is reachable through the child Chain Agent that produced it.
    # Preserve that verified session binding so selecting the output cannot
    # silently discard the execution transcript.
    assert child_run_link["href"]["session_id"] == rerun.child_session_id
    hierarchy = body["projection"]["hierarchy"]
    assert hierarchy["ref"]["id"] == "main-session"
    source_chain = next(
        child for child in hierarchy["children"]
        if child["ref"]["id"] == "chain-a"
    )
    assert any(
        child["ref"]["id"] == rerun.child_chain_id
        for child in source_chain["children"]
    )


def test_agent_audit_export_follows_confirmed_operation_into_child_terminal_result(rerun) -> None:
    response = _session_read(rerun, "/audit")

    assert response.status_code == 200
    audit = response.json()["audit"]
    operation = next(item for item in audit["operations"] if item["record_id"] == rerun.record_id)
    assert operation["child_session"]["session_id"] == rerun.child_session_id
    assert operation["terminal_result"]["status"] == "completed"
    assert operation["terminal_result"]["source"] == "child_session"
    assert rerun.child_run_id in response.json()["markdown"]


def test_agent_audit_export_states_when_no_child_terminal_result_exists(rerun) -> None:
    child_log = (
        rerun.project_root
        / "workbench"
        / "agent-sessions"
        / f"{rerun.child_session_id}.jsonl"
    )
    child_log.write_text("", encoding="utf-8")
    response = _session_read(rerun, "/audit", format="markdown")

    assert response.status_code == 200
    assert "terminal result is absent" in response.text


def test_agent_audit_html_is_a_document_not_markdown_in_a_pre(rerun) -> None:
    """Found by a live browser session, not by the deterministic suite.

    The HTML format was the Markdown rendering escaped inside one ``<pre>``, so
    a reader who chose HTML got a wall of monospace text with literal ``#`` and
    ``**`` still in it. Nothing tested the rendering, only the JSON and
    Markdown payloads, so "exports as JSON, Markdown or HTML" stayed true by
    name while the third format carried none of the value.
    """
    response = _session_read(rerun, "/audit", format="html")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text

    # Structure a reader can move around, rather than one preformatted block.
    assert "<h1>Agent audit</h1>" in body
    assert "<h2>Transcript" in body
    assert "<h2>Operations" in body
    assert "<pre>" not in body.split("<h2>Transcript")[0], (
        "the header region should not be a preformatted dump"
    )

    # Markdown syntax must have been rendered away, not escaped and shipped.
    assert "# Agent audit" not in body
    assert "## Transcript" not in body

    # The evidence itself still has to be there.
    assert rerun.child_run_id in body
    assert rerun.child_session_id in body

    # Long machine payloads are folded, not dropped and not inlined whole.
    assert "<details>" in body


def test_agent_messages_include_durable_navigation_refs(rerun) -> None:
    response = _session_read(rerun)

    assert response.status_code == 200
    messages = response.json()["messages"]
    user_message = next(message for message in messages if message["role"] == "user")
    assert any(
        link["href"].get("operation_record_id") == rerun.record_id
        for link in user_message["navigation"]
    )


def test_graph_projection_returns_the_node_and_its_agent_links(rerun) -> None:
    with TestClient(app) as client:
        response = client.get(
            "/agent/navigation/graph",
            params={
                "project_root": str(rerun.project_root),
                "run_id": rerun.source_run_id,
                "node_ref": rerun.source_node_ref,
                "forest_node_key": rerun.source_forest_node_key,
            },
        )

    assert_status(response, 200)
    projection = response.json()["projection"]
    assert projection["subject"]["kind"] == "graph_node"
    assert projection["subject"]["available"] is True


def test_graph_projection_rejects_unknown_scope(tmp_path: Path) -> None:
    project_root = _empty_project(tmp_path)
    with TestClient(app) as client:
        response = client.get(
            "/agent/navigation/graph",
            params={
                "project_root": str(project_root),
                "run_id": "unknown-run",
                "node_ref": "model:ols_1",
            },
        )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "AGENT_NAVIGATION_NOT_FOUND"


def test_get_operation_projection_is_read_only(rerun) -> None:
    response = _session_read(rerun, f"/operations/{rerun.record_id}")

    assert response.status_code == 200
    assert response.json()["operation"]["record_id"] == rerun.record_id


def test_get_activity_projection_returns_durable_operation_and_diff(rerun, monkeypatch) -> None:
    from collections import Counter
    from workbench.agent.operations import OperationRecordStore

    reads = Counter()

    def observe(store, method):
        original = getattr(store, method)
        def counted(*args, **kwargs):
            reads[store.__name__] += 1
            return original(*args, **kwargs)
        monkeypatch.setattr(store, method, counted)

    observe(JsonlSessionRepository, "list_metadata")
    observe(ChainStore, "list_records")
    observe(OperationRecordStore, "list_records")
    observe(ProposalStore, "latest_revision_status")
    with TestClient(app) as client:
        response = project_get(client, "/agent/activity", rerun.project_root)

    assert response.status_code == 200
    assert reads == {"JsonlSessionRepository": 1, "ChainStore": 1, "OperationRecordStore": 1,
                     "ProposalStore": 1}, reads
    activities = response.json()["activities"]
    assert len(activities) == 1
    activity = activities[0]
    assert activity["kind"] == "operation"
    assert activity["activity_id"] == rerun.record_id
    assert activity["main"]["id"] == "main-session"
    assert activity["chain"]["id"] == "chain-a"
    assert activity["operation"]["id"] == rerun.record_id
    assert activity["status"] == "completed"
    assert activity["effect_status"] == "committed"
    assert activity["projection_status"] == "complete"
    assert activity["diff_ref"]["changed"] == ["covariance"]
    assert activity["verification"]["passed"] is True
    assert {link["kind"] for link in activity["links"]} >= {
        "proposal",
        "graph_node",
        "run",
        "fork",
        "chain",
        "agent_session",
        "diff",
    }
    assert activity["diff"]["href"]["diff"] == "1"
    hierarchy = response.json()["hierarchy"]
    assert hierarchy["ref"]["kind"] == "agent_session"
    assert any(
        child["ref"]["kind"] == "operation"
        and any(grandchild["ref"]["kind"] == "diff" for grandchild in child["children"])
        for child in hierarchy["children"][0]["children"]
    )
    assert {event["event_type"] for event in response.json()["events"]} >= {
        "proposal_ready",
        "proposal_confirmed",
        "operation_completed",
    }


def test_activity_reports_a_conflict_before_showing_a_misfiled_session(rerun):
    path = rerun.repository.sessions_dir / f"{rerun.chain_session_id}.meta.json"
    data = {**json.loads(path.read_bytes()), "session_id": "main-session"}
    path.write_text(json.dumps(data))
    with TestClient(app) as client:
        response = project_get(client, "/agent/activity", rerun.project_root)
    assert_status(response, 409)
    assert response.json()["error"]["code"] == "AGENT_ACTIVITY_CONFLICT"
    assert rerun.record_id not in response.text


def test_graph_fork_proposal_route_confirms_into_child_agent_without_child_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_provider(*args, **kwargs):
        raise AssertionError("Manual graph fork must not construct a provider")

    monkeypatch.setattr("workbench.http.agent_route_runtime.OpenAICompatibleModelAdapter", no_provider)
    monkeypatch.setattr("workbench.http.agent_route_runtime.load_llm_config", no_provider)
    project_root = _project_with_run(tmp_path)

    with TestClient(app) as client:
        created = project_request(client.post, "/agent/fork-proposals", project_root, {
            "source_run_id": "run-a",
            "source_node_ref": "model:ols_1",
            "active_head_run_id": "run-a",
            "reason": "从当前图节点开启新的 Agent 分支",
        })

        assert_status(created, 200)
        body = created.json()
        assert body["proposal"]["operation_id"] == "graph.fork"
        assert body["navigation"]["kind"] == "proposal"
        assert body["navigation"]["href"]["run_id"] == "run-a"
        assert body["navigation"]["href"]["forest_node_key"] == body["proposal"]["target"]["forest_node_key"]
        session_id = body["session_id"]
        proposal = body["proposal"]

        confirmed = _confirm(client, project_root, session_id, proposal, 'run-a')

        assert_status(confirmed, 200)
        operation = confirmed.json()["operation"]
        assert operation["operation_id"] == "graph.fork"
        assert operation["status"] == "completed"
        assert operation["verification"]["passed"] is True
        assert operation["execution"]["execution_key"].startswith("exec_")
        assert operation["execution"]["bindings"]["fork_id"] == operation["outputs"]["fork_id"]
        assert operation["execution"]["bindings"]["child_chain_id"] == operation["outputs"]["child_chain_id"]
        assert "target_run_id" not in operation["outputs"]
        assert operation["outputs"]["fork_id"]
        assert operation["outputs"]["child_chain_id"]
        assert operation["outputs"]["child_session_id"]
        assert sorted(path.name for path in (project_root / "runs").iterdir()) == ["run-a"]
        assert (project_root / "workbench" / "forks").is_dir()


def test_graph_fork_proposal_rejects_a_request_head_outside_chain_scope(
    tmp_path: Path,
) -> None:
    project_root = _project_with_run(tmp_path)
    run_b = project_root / "runs" / "run-b"
    run_b.mkdir()
    (run_b / "run_manifest.json").write_text(
        json.dumps({"status": "completed"}),
        encoding="utf-8",
    )

    with TestClient(app) as client:
        session = project_request(client.post, "/agent/sessions", project_root, {
            "role": "chain",
            "chain_id": "chain-a",
            "run_id": "run-b",
            "context_packet": {},
        })
        assert_status(session, 200)

        proposal = project_request(client.post, "/agent/fork-proposals", project_root, {
            "session_id": session.json()["session_id"],
            "source_run_id": "run-a",
            "source_node_ref": "model:ols_1",
            "active_head_run_id": "run-a",
        })

    assert proposal.status_code == 409
    assert proposal.json()["error"]["code"] == "AGENT_PROPOSAL_STALE"


class ToolCallingAdapter(FakeAgentAdapter):
    """First turn asks for inspect_node_context, second turn summarizes."""

    instances: list["ToolCallingAdapter"] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        if len(ToolCallingAdapter.instances[-1].requests) == 1:
            yield tool_event(
                request.request_id, "call-inspect-1", "inspect_node_context",
                {"owner_run_id": "run-a", "op_node_id": "model:ols_1", "active_head_run_id": "run-a"},
            )
            yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")
            return
        yield ModelStreamEvent.text_delta(request.request_id, "模型上下文已核对，无需变更。")
        yield ModelStreamEvent.done(request.request_id)


class ProposalCallingAdapter(FakeAgentAdapter):
    """Use the structured proposal tool after one scoped inspection."""

    instances: list["ProposalCallingAdapter"] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        if len(self.requests) == 1:
            yield tool_event(
                request.request_id, "call-inspect-for-proposal", "inspect_node_context",
                {"owner_run_id": "run-a", "op_node_id": "model:ols_1", "active_head_run_id": "run-a"},
            )
            yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")
            return

        if len(self.requests) == 2:
            tool_messages = [
                message for message in request.messages if message.get("role") == "tool"
            ]
            context = json.loads(tool_messages[-1]["content"])["output"]
            yield tool_event(
                request.request_id, "call-propose", "run_operation",
                {
                    "operation_id": "model.rerun",
                    "operation_version": "v1",
                    "target": node_target("run-a", "model:ols_1", context["node_hash"], context["forest_node_key"]),
                    "preconditions": node_conditions(
                        context['context_version'], context['context_fingerprint'], 'run-a',
                        context['owner_resolution'],
                    ),
                    "changes": {"covariance": {"old": "robust", "new": "unadjusted"}},
                    "evidence_refs": ["result:r_squared=1.0"],
                    "expected_effect": ["standard errors may change"],
                    "risks": ["unadjusted errors assume homoskedasticity"],
                },
            )
            yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")
            return

        yield ModelStreamEvent.text_delta(request.request_id, "proposal is ready for confirmation")
        yield ModelStreamEvent.done(request.request_id)


def _write_inspectable_run(project_root: Path) -> None:
    import json as _json

    from workbench.graph_model import Graph, Node, NodeKind, Stage
    from workbench.graph_store import GraphStore

    runs_root = project_root / "runs"
    run_root = runs_root / "run-a"
    run_root.mkdir(parents=True)
    from workbench.lineage.upload_store import store_upload_bytes
    upload_sha = store_upload_bytes(project_root, b"y,x\n2,1\n4,2\n6,3\n", filename="source.csv")
    GraphStore(runs_root).write(
        Graph(
            schema_version=3,
            run_id="run-a",
            nodes={
                "model:ols_1": Node(
                    id="model:ols_1",
                    kind=NodeKind.MODEL,
                    display_label="OLS",
                    created_at="2026-07-14T00:00:00+00:00",
                    parent_stage_id=None,
                    branch_id="main",
                    stage=Stage.MODEL,
                )
            },
            edges={},
            branches={},
        )
    )
    (run_root / "node_index.json").write_text(
        _json.dumps({"model:ols_1": {"node_hash": "hash-a"}}), encoding="utf-8"
    )
    (run_root / "run_inputs.json").write_text(
        _json.dumps({"rerun_of": None, "form": {"model_type": "ols", "y": "y", "x": "x"},
                     "upload": {"sha256": upload_sha, "filename": "source.csv"}}),
        encoding="utf-8",
    )
    (run_root / "run_manifest.json").write_text(
        _json.dumps(
            {
                "status": "completed",
                "started_at": "2026-07-14T00:00:00+00:00",
                "model_routing": {
                    "requested_model_type": "ols",
                    "effective_model_type": "ols",
                },
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize("question", ["提出只修改 covariance 的结构化 proposal。", "Propose only a covariance change."])
def test_chain_turn_persists_structured_proposal_from_tool_call(
    tmp_path: Path,
    monkeypatch,
    question,
) -> None:
    ProposalCallingAdapter.instances.clear()
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    monkeypatch.setattr(agent_route_runtime, "OpenAICompatibleModelAdapter", ProposalCallingAdapter)
    project_root = _project_with_run(tmp_path)

    with TestClient(app) as client:
        created = _create_chain(client, project_root)
        assert created.status_code == 200
        session_id = created.json()["session_id"]

        turn = client.post(
            f"/agent/sessions/{session_id}/turns",
            params={"project_root": str(project_root)},
            json={"question": question},
        )
        assert_status(turn, 200)
        payload = turn.json()
        assert payload["session"]["proposals"]
        proposal = payload["session"]["proposals"][0]
        assert proposal["operation_id"] == "model.rerun"
        assert proposal["status"] == "pending"
        assert proposal["changes"] == {
            "covariance": {"old": "robust", "new": "unadjusted"}
        }
        text = payload["assistant"]["content"]
        if question.isascii():
            assert text.startswith("A proposal (model.rerun)")
            assert "Change covariance from robust to unadjusted" in text
        else:
            assert text.startswith("已生成待确认的提案（model.rerun）")
            assert "将 covariance 从 robust 改为 unadjusted" in text and "Change covariance" not in text

    assert not list((project_root / "runs").glob("run-b"))


def _snapshot(project_root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(project_root)): path.read_bytes()
        for path in sorted(project_root.rglob("*"))
        if path.is_file() and "workbench" not in path.parts
    }


def _create_route_proposal(
    project_root: Path,
    *,
    session_id: str,
    chain_id: str = "chain-a",
):
    context = build_rerun_operation_context(
        project_root / "runs",
        request_id="route-proposal-context",
        owner_run_id="run-a",
        op_node_id="model:ols_1",
        active_head_run_id="run-a",
    )
    return ProposalStore(project_root / "workbench").create(
        session_id=session_id,
        chain_id=chain_id,
        operation_id="model.rerun",
        target=node_target("run-a", "model:ols_1", context.node_hash, context.forest_node_key),
        preconditions=node_conditions(
            context.context_version, context.context_fingerprint, "run-a", context.owner_resolution,
        ),
        changes={"covariance": {"old": "nonrobust", "new": "HC1"}},
        evidence_refs=["diagnostic:MODEL_DIAGNOSTIC_WARNING"],
        expected_effect=["standard errors may change"],
        risks=["small samples may overinflate standard errors"],
    )


@pytest.mark.parametrize("grant_session", [False, True])
def test_proposal_is_listed_and_confirmation_is_pending_without_rerun_mutation(
    tmp_path: Path,
    monkeypatch,
    grant_session: bool,
) -> None:
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    project_root = _project_with_run(tmp_path)

    with TestClient(app) as client:
        created = _create_chain(client, project_root)
        assert created.status_code == 200
        session_id = created.json()["session_id"]
        proposal = _create_route_proposal(project_root, session_id=session_id)

        listed = project_get(client, f"/agent/sessions/{session_id}/proposals", project_root)
        assert listed.status_code == 200
        [listed_proposal] = listed.json()["proposals"]
        assert listed_proposal.pop("readable")  # the card's sentences
        assert listed_proposal.pop("session_grant_class") == "derive"
        assert listed_proposal == proposal.to_dict() | {"status": "pending"}

        confirmed = _confirm(client, project_root, session_id, proposal, 'run-a', grant_session=grant_session)
        assert_status(confirmed, 200)
        payload = confirmed.json()
        assert payload["proposal"]["status"] == "confirmed"
        # Design §8.2: user confirmation IS the execution gate — the endpoint
        # runs the request-independent executor immediately. This fixture run
        # is not genuinely rerunnable, so the operation must land as a durable
        # `failed` record (never a fake success) and no ghost child run may
        # appear. The healthy end-to-end path is covered by
        # test_confirmed_proposal_executes_rerun_and_reconciles_to_completion.
        assert payload["operation"]["status"] == "failed"
        assert payload["operation"]["error"]
        assert payload["operation"]["proposal_id"] == proposal.proposal_id
        assert list((project_root / "runs").iterdir()) == [project_root / "runs" / "run-a"]
        metadata = JsonlSessionRepository(project_root / "workbench").get_metadata(session_id)
        assert metadata.get("permission_grants", []) == ([{"class": "derive"}] if grant_session else [])
        repeated = _confirm(client, project_root, session_id, proposal, 'run-a', grant_session=True)
        assert repeated.status_code == (200 if grant_session else 409), repeated.text
        assert JsonlSessionRepository(project_root / "workbench").get_metadata(session_id).get("permission_grants", []) == metadata.get("permission_grants", [])


def test_proposal_confirmation_is_scoped_and_stale_context_fails_closed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    project_root = _project_with_run(tmp_path)

    with TestClient(app) as client:
        first = project_request(client.post, "/agent/sessions", project_root, {
            "role": "chain",
            "chain_id": "chain-a",
            "run_id": "run-a",
            "context_packet": {},
        }).json()["session_id"]
        second = project_request(client.post, "/agent/sessions", project_root, {
            "role": "chain",
            "chain_id": "chain-b",
            "run_id": "run-a",
            "context_packet": {},
        }).json()["session_id"]
        proposal = _create_route_proposal(project_root, session_id=first)

        other_scope = project_get(client, f"/agent/sessions/{second}/proposals", project_root)
        assert other_scope.status_code == 200
        assert other_scope.json()["proposals"] == []

        crossed = _confirm(client, project_root, second, proposal, 'run-a')
        assert crossed.status_code == 404
        assert crossed.json()["error"]["code"] == "AGENT_PROPOSAL_NOT_FOUND"

        stale = _confirm(client, project_root, first, proposal, 'run-no-longer-current')
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "AGENT_PROPOSAL_STALE"
        assert not list((project_root / "workbench" / "operation-records").glob("*.jsonl"))


def test_proposal_confirmation_uses_chain_store_active_head(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A request must not replace the ChainStore's authoritative active head."""
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    project_root = _project_with_run(tmp_path)
    run_b = project_root / "runs" / "run-b"
    run_b.mkdir()
    (run_b / "run_manifest.json").write_text(
        json.dumps({"status": "completed"}),
        encoding="utf-8",
    )

    with TestClient(app) as client:
        created = project_request(client.post, "/agent/sessions", project_root, {
            "role": "chain",
            "chain_id": "chain-a",
            "run_id": "run-b",
            "context_packet": _context_packet(),
        })
        assert_status(created, 200)
        session_id = created.json()["session_id"]

        proposal = _create_route_proposal(project_root, session_id=session_id)
        confirmed = _confirm(client, project_root, session_id, proposal, 'run-a')

    assert confirmed.status_code == 409
    assert confirmed.json()["error"]["code"] == "AGENT_PROPOSAL_STALE"


def test_proposal_decline_is_a_scoped_append_only_decision(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Declining a proposal records the user's decision without executing it."""
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    project_root = _project_with_run(tmp_path)

    with TestClient(app) as client:
        session_id = project_request(client.post, "/agent/sessions", project_root, {
            "role": "chain",
            "chain_id": "chain-a",
            "run_id": "run-a",
            "context_packet": {},
        }).json()["session_id"]
        proposal = _create_route_proposal(project_root, session_id=session_id)
        path = f"/agent/sessions/{session_id}/proposals/{proposal.proposal_id}/decline"
        params = {"project_root": str(project_root)}
        stale = client.post(path, params=params, json={"revision": proposal.revision + 1, "fingerprint": proposal.fingerprint})
        assert_status(stale, 409)
        assert ProposalStore(project_root / "workbench").latest_status(proposal.proposal_id) == "pending"
        body = {"revision": proposal.revision, "fingerprint": proposal.fingerprint, "reason": "保留当前模型设定"}
        declined = client.post(
            path, params=params, json=body,
        )

        assert_status(declined, 200)
        payload = declined.json()
        assert payload["status"] == "declined"
        assert payload["continue_after_decline"] is True
        repeated = client.post(path, params=params, json=body)
        assert repeated.status_code == 200 and repeated.json()["continue_after_decline"] is False
        notices = [entry for entry in JsonlSessionRepository(project_root / "workbench").get_branch(session_id)
                   if entry.payload.get("message_type") == "operation_proposal_declined"]
        assert len(notices) == 1
        assert payload["proposal"]["status"] == "declined"
        assert payload["proposal"]["decision"]["reason"] == "保留当前模型设定"
        assert not list((project_root / "workbench" / "operation-records").glob("*.jsonl"))
        assert not list((project_root / "runs").glob("run-child*"))

        confirmed = _confirm(client, project_root, session_id, proposal, 'run-a')
        assert confirmed.status_code == 409
        assert confirmed.json()["error"]["code"] == "AGENT_PROPOSAL_CONFLICT"


def test_proposal_revision_route_preserves_scope_and_rejects_stale_revision(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Revision edits only the allowlisted proposal payload, never its target."""
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    project_root = _project_with_run(tmp_path)

    with TestClient(app) as client:
        session_id = client.post(
            "/agent/sessions",
            params={"project_root": str(project_root)},
            json={"role": "chain", "chain_id": "chain-a", "context_packet": {}},
        ).json()["session_id"]
        proposal = _create_route_proposal(project_root, session_id=session_id)

        revised = project_request(
            client.post, f"/agent/sessions/{session_id}/proposals/{proposal.proposal_id}/revise", project_root, {
                "base_revision": proposal.revision,
                "changes": {"covariance": {"old": "robust", "new": "unadjusted"}},
                "expected_effect": ["standard errors change"],
            },
        )

        assert_status(revised, 200)
        payload = revised.json()
        assert payload["status"] == "pending"
        assert payload["proposal"]["revision"] == 2
        assert payload["proposal"]["changes"]["covariance"]["new"] == "unadjusted"
        assert payload["proposal"]["target"] == proposal.target
        assert payload["proposal"]["preconditions"] == proposal.preconditions

        stale = client.post(
            f"/agent/sessions/{session_id}/proposals/{proposal.proposal_id}/revise",
            params={"project_root": str(project_root)},
            json={"base_revision": proposal.revision, "changes": {"covariance": "HC1"}},
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "AGENT_PROPOSAL_CONFLICT"

        invalid = client.post(
            f"/agent/sessions/{session_id}/proposals/{proposal.proposal_id}/revise",
            params={"project_root": str(project_root)},
            json={"base_revision": 2, "changes": {}},
        )
        assert invalid.status_code == 422
        assert invalid.json()["error"]["code"] == "AGENT_PROPOSAL_INVALID"


@pytest.mark.parametrize("execution_policy", ["auto_read_only", "proposal_only"])
def test_chain_turn_wires_scoped_read_only_tools_without_mutation(
    tmp_path: Path,
    monkeypatch,
    execution_policy,
) -> None:
    constructed = []
    original_orchestrator = agent_turn_routes.WorkbenchOrchestrator
    def capture_orchestrator(*args, **kwargs):
        instance = original_orchestrator(*args, **kwargs)
        constructed.append(instance)
        return instance
    monkeypatch.setattr(agent_turn_routes, "WorkbenchOrchestrator", capture_orchestrator)
    ToolCallingAdapter.instances.clear()
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    monkeypatch.setattr(agent_route_runtime, "OpenAICompatibleModelAdapter", ToolCallingAdapter)
    project_root = _project_with_run(tmp_path)
    before = _snapshot(project_root)

    with TestClient(app) as client:
        created = client.post(
            "/agent/sessions",
            params={"project_root": str(project_root)},
            json={"role": "chain", "chain_id": "chain-a", "run_id": "run-a",
                  "context_packet": _context_packet()},
        )
        session_id = created.json()["session_id"]

        turn = client.post(
            f"/agent/sessions/{session_id}/turns",
            params={"project_root": str(project_root)},
            json={"question": "检查这个模型节点的上下文。", "execution_policy": execution_policy},
        )
        assert turn.status_code == 200
        assert constructed[-1].execution_policy == execution_policy
        assert turn.json()["assistant"]["content"] == "模型上下文已核对，无需变更。"

        # The route (not the model) attached the chain-scoped tool descriptors.
        adapter = ToolCallingAdapter.instances[-1]
        tool_ids = {
            tool.get("tool_id") or tool.get("function", {}).get("name")
            for tool in adapter.requests[0].tools
        }
        assert "inspect_node_context" in tool_ids
        assert "run_operation" in tool_ids
        proposal_tool = next(
            tool for tool in adapter.requests[0].tools if tool.get("tool_id") == "run_operation"
        )
        proposal_schema = proposal_tool["input_schema"]
        # The envelope stays shape-agnostic: a `oneOf` is an AND with its
        # parent, so requiring model.rerun's target here would make every other
        # operation unproposable (it did — data.columns.cast could not be
        # proposed at all). Each operation's real shape lives in its branch.
        assert proposal_schema["properties"]["target"] == {"type": "object"}
        assert proposal_schema["properties"]["preconditions"] == {"type": "object"}

        rerun_branch = next(
            item
            for item in proposal_schema["oneOf"]
            if item["properties"]["operation_id"]["const"] == "model.rerun"
        )
        # Node identity is backend-bound (design §5.3): references only.
        assert rerun_branch["properties"]["target"]["required"] == ["run_id", "node_ref"]
        assert {"node_hash", "forest_node_key"} <= set(rerun_branch["properties"]["target"]["properties"])
        preconditions = rerun_branch["properties"]["preconditions"]
        assert preconditions["required"] == []
        assert {"context_version", "context_fingerprint", "owner_resolution"} <= preconditions["properties"].keys()

        # The tool result is durable typed evidence in the session transcript.
        messages = turn.json()["session"]["messages"]
        tool_messages = [m for m in messages if m["role"] == "tool"]
        assert len(tool_messages) == 1
        payload = json.loads(tool_messages[0]["content"])
        assert payload["ok"] is True
        assert payload["output"]["context_version"] == "node-operation-context/v1"
        assert payload["output"]["owner_run_id"] == "run-a"

        # Tool lifecycle is observable and replayable through the event cursor.
        events = project_get(client, f"/agent/sessions/{session_id}/events", project_root).json()["events"]
        types = [event["event_type"] for event in events]
        assert "tool_execution_start" in types
        assert "tool_execution_end" in types
        seqs = [event["seq"] for event in events]
        assert seqs == sorted(seqs)

    # Read-only inspection: nothing outside workbench/ metadata changed.
    assert _snapshot(project_root) == before


def test_main_role_turn_exposes_project_evidence_and_permissioned_operation_tools(
    tmp_path: Path,
    monkeypatch,
) -> None:
    FakeAgentAdapter.instances.clear()
    _configure_adapter(monkeypatch)
    project_root = _empty_project(tmp_path)

    with TestClient(app) as client:
        created = project_request(
            client.post, "/agent/sessions", project_root, {"role": "main", "context_packet": _context_packet()})
        session_id = created.json()["session_id"]
        turn = project_request(
            client.post, f"/agent/sessions/{session_id}/turns", project_root, {"question": "总结项目状态。"})
    assert turn.status_code == 200
    tool_ids = {
        tool["tool_id"] for tool in FakeAgentAdapter.instances[-1].requests[0].tools
    }
    evidence_tools = {
        # Rows go to the user's screen; the provider sees them only if the
        # project's sharing policy allows rows (workbench.egress).
        "show_dataset_rows",
        "calculate",
        "inspect_project_model_coefficients",
        "inspect_project_coefficient_transforms",
        "inspect_project_dataset_schema",
        "inspect_project_model_figure_evidence",
        "inspect_project_linear_interaction_effects",
        "inspect_project_notebook_workflow_results",
        "inspect_notebook_state",
        "inspect_project_numeric_summary",
        "inspect_project_statistical_evidence",
        # Earlier conversations of this project (agent/recall.py), read-only.
        "search_project_conversations",
        "read_project_conversation",
        "inspect_request_details",
        # Reference discovery and checks read evidence without changing it.
        "inspect_builtin_skills",
        "inspect_custom_skills",
        "inspect_extensions",
        "check_model_claims",
        "show_chart",
        "read_reports",
        "inspect_analysis_completion",
    }
    operation_tools = {"run_operation", "update_plan", "plan_analysis", "revalidate_notebook_option"}
    source_tools = {"list_project_datasets", "inspect_data_schema", "inspect_node_context", "inspect_operation_contract"}
    assert tool_ids == evidence_tools | source_tools | operation_tools
    for tool in FakeAgentAdapter.instances[-1].requests[0].tools:
        assert tool["side_effect"] == ("proposal" if tool["tool_id"] in operation_tools else "none")
    descriptor = next(
        tool
        for tool in FakeAgentAdapter.instances[-1].requests[0].tools
        if tool["tool_id"] == "inspect_project_dataset_schema"
    )
    assert descriptor["side_effect"] == "none"
    assert descriptor["scope_requirements"] == ["project"]
    protocol_messages = [
        message
        for message in FakeAgentAdapter.instances[-1].requests[0].messages
        if message.get("name") == "workbench_global_agent_protocol"
    ]
    assert len(protocol_messages) == 1
    assert "project-level research Agent" in protocol_messages[0]["content"]
    assert "never invent" in protocol_messages[0]["content"].lower()
    assert "inspect_project_model_coefficients" in protocol_messages[0]["content"]
    assert "at most four exact persisted term names per call" in protocol_messages[0]["content"]
    assert "inspect_project_coefficient_transforms" in protocol_messages[0]["content"]
    assert "inspect_project_dataset_schema" in protocol_messages[0]["content"]
    assert "inspect_project_model_figure_evidence" in protocol_messages[0]["content"]
    assert "inspect_project_notebook_workflow_results" in protocol_messages[0]["content"]
    assert "one receipt lookup with up to sixteen visible candidate run ids" in protocol_messages[0]["content"]
    assert "do not inspect a dataset schema merely to restate a declared model specification" in protocol_messages[0]["content"].lower()
    assert "inspect_project_numeric_summary" in protocol_messages[0]["content"]
    assert "inspect_project_linear_interaction_effects" in protocol_messages[0]["content"]
    assert "one recorded unit" in protocol_messages[0]["content"]
    assert "overlap" in protocol_messages[0]["content"]
    assert "exact sign" in protocol_messages[0]["content"]
    assert "mechanically copy those returned fields" in protocol_messages[0]["content"]
    assert "contradicts the returned p value" in protocol_messages[0]["content"]
    assert "nonrobust significance is false" in protocol_messages[0]["content"]
    assert "inference changes under the two covariance assumptions" in protocol_messages[0]["content"]
    assert "caused by heteroskedasticity" in protocol_messages[0]["content"]
    assert "standard-error size alone does not establish" in protocol_messages[0]["content"]
    assert "a signal, an indication, a hint, or a suggestion" in protocol_messages[0]["content"]
    assert "conditional association, not a causal effect" in protocol_messages[0]["content"]
    assert "variable's real-world meaning" in protocol_messages[0]["content"]
    assert "unique counts do not establish whether a covariate changes within entities" in protocol_messages[0]["content"]
    workflow_descriptor = next(
        tool
        for tool in FakeAgentAdapter.instances[-1].requests[0].tools
        if tool["tool_id"] == "inspect_project_notebook_workflow_results"
    )
    assert workflow_descriptor["input_schema"]["properties"]["run_ids"]["maxItems"] == 16


def test_main_turn_refreshes_protocol_for_existing_session(
    tmp_path: Path,
    monkeypatch,
) -> None:
    FakeAgentAdapter.instances.clear()
    _configure_adapter(monkeypatch)
    project_root = _empty_project(tmp_path)

    with TestClient(app) as client:
        created = project_request(
            client.post, "/agent/sessions", project_root, {"role": "main", "context_packet": _context_packet()})
        session_id = created.json()["session_id"]
        marker = "PROTOCOL_UPGRADE_MARKER"
        monkeypatch.setattr(
            agent_route_context,
            "MAIN_AGENT_PROTOCOL",
            f"{agent_route_context.MAIN_AGENT_PROTOCOL}\n- {marker}",
        )
        turn = project_request(
            client.post, f"/agent/sessions/{session_id}/turns", project_root, {"question": "读取现有证据。"})

    assert turn.status_code == 200
    protocol_messages = [
        message
        for message in FakeAgentAdapter.instances[-1].requests[0].messages
        if message.get("name") == "workbench_global_agent_protocol"
    ]
    assert any(marker in message["content"] for message in protocol_messages)


class ProposingAdapter(FakeAgentAdapter):
    """Emits one run_operation call built from real project state."""

    instances: list["ProposingAdapter"] = []
    proposal_arguments: dict = {}

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        if len(self.requests) == 1:
            yield tool_event(
                request.request_id, "call-propose-1", "run_operation", ProposingAdapter.proposal_arguments,
            )
            yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")
            return
        yield ModelStreamEvent.text_delta(request.request_id, "已生成待确认的 rerun 提议。")
        yield ModelStreamEvent.done(request.request_id)


def _configure_proposals(monkeypatch):
    ProposingAdapter.instances.clear()
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    monkeypatch.setattr(agent_route_runtime, "OpenAICompatibleModelAdapter", ProposingAdapter)


def _await_completed(client, project, run_id):
    import time

    for _ in range(150):
        status = fetch_run(client, run_id, str(project.root)).json().get("status")
        if status in {"completed", "failed"}:
            break
        time.sleep(0.1)
    assert status == "completed"


def _proposal_parent(client, tmp_path, *, metadata=False):
    import io

    if metadata:
        project = create_project(tmp_path, "metadata")
        rows = "\n".join(f"{1 + 2 * i + (i % 3)},{i},{['n', 's', 'w'][i % 3]}" for i in range(40))
        created_run = client.post(
            "/runs",
            data={"project_root": str(project.root), "mode": "auto", "model_type": "ols", "y": "y", "x": "x1"},
            files={"file": ("d.csv", io.BytesIO(("y,x1,region\n" + rows + "\n").encode()), "text/csv")},
        )
    else:
        project = create_project(tmp_path, "demo")
        rows = "\n".join(f"{1 + 2 * i},{i},{i * 3}" for i in range(35))
        created_run = post_csv_run(client, {
            "project_root": str(project.root),
            "mode": "auto",
            "model_type": "ols",
            "y": "y",
            "x": "x1,x2",
        }, "d.csv", io.BytesIO(("y,x1,x2\n" + rows + "\n").encode()))
    run_id = created_run.json()["run_id"]
    _await_completed(client, project, run_id)
    node_index = json.loads((project.root / "runs" / run_id / "node_index.json").read_text())
    node = next(k for k in node_index if k.startswith("model:"))
    return project, run_id, node, node_index[node]["node_hash"]


def _proposal_fingerprint(project, parent_run_id, model_node_id, node_hash, request_id):
    return compute_context_fingerprint(
        project.root / "runs",
        NodeWriteOperationRequestV1(
            request_id=request_id, operation="rerun", context_version="node-operation-context/v1",
            context_fingerprint="pending", owner_run_id=parent_run_id, op_node_id=model_node_id,
            node_hash=node_hash, forest_node_key=node_hash,
            owner_resolution="active_head_contains_node", active_head_run_id=parent_run_id,
        ),
    )


def test_natural_language_turn_can_propose_registry_enabled_graph_fork(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _configure_proposals(monkeypatch)
    project_root = _project_with_run(tmp_path)
    ProposingAdapter.proposal_arguments = {
        "operation_id": "graph.fork",
        "operation_version": "v1",
        "target": node_target("run-a", "model:ols_1", "model-hash-from-model", "forest-key-from-model"),
        "preconditions": node_conditions(
            "node-operation-context/v1", "fingerprint-from-model", "run-a", "model-guess",
        ),
        "changes": {"reason": "尝试另一套稳健标准误"},
        "evidence_refs": ["node:model:ols_1"],
        "expected_effect": ["创建一个新的 Agent 分支"],
        "risks": ["分支尚未执行新的统计 run"],
    }

    with TestClient(app) as client:
        created = _create_chain(client, project_root)
        session_id = created.json()["session_id"]
        turn = project_request(
            client.post, f"/agent/sessions/{session_id}/turns", project_root, {"question": "从当前节点创建一个新分支。"})

    assert_status(turn, 200)
    proposals = turn.json()["session"]["proposals"]
    assert len(proposals) == 1
    proposal = proposals[0]
    assert proposal["operation_id"] == "graph.fork"
    assert proposal["target"]["node_hash"] != "model-hash-from-model"
    assert proposal["target"]["forest_node_key"] != "forest-key-from-model"
    assert proposal["target"]["source_session_entry_id"]

    with TestClient(app) as client:
        confirmed = _confirm(client, project_root, session_id, proposal, 'run-a')

    assert_status(confirmed, 200)
    operation = confirmed.json()["operation"]
    assert operation["operation_id"] == "graph.fork"
    assert operation["status"] == "completed"
    assert "target_run_id" not in operation["outputs"]
    assert operation["execution"]["bindings"]["fork_id"] == operation["outputs"]["fork_id"]
    assert operation["verification"]["checks"] == {
        "fork_record": True,
        "child_chain": True,
        "child_session": True,
    }
    assert not list((project_root / "runs").glob("run-*child*"))


def test_unsupported_natural_language_operation_creates_no_proposal_or_effect(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _configure_proposals(monkeypatch)
    project_root = _project_with_run(tmp_path)
    ProposingAdapter.proposal_arguments = {
        "operation_id": "data.cleaning",
        "operation_version": "v1",
        "target": node_target("run-a", "model:ols_1", "model-hash-from-model", "forest-key-from-model"),
        "preconditions": node_conditions(
            "node-operation-context/v1", "fingerprint-from-model", "run-a", "model-guess",
        ),
        "changes": {"rule": "drop missing values"},
        "evidence_refs": [],
        "expected_effect": ["change data"],
        "risks": [],
    }

    with TestClient(app) as client:
        created = _create_chain(client, project_root)
        session_id = created.json()["session_id"]
        turn = project_request(
            client.post, f"/agent/sessions/{session_id}/turns", project_root, {"question": "直接修改缺失值清洗规则。"})

    assert_status(turn, 200)
    assert turn.json()["session"]["proposals"] == []
    assert not list((project_root / "workbench" / "operation-records").glob("*.jsonl"))
    assert not list((project_root / "runs").glob("run-*child*"))


def test_confirmed_proposal_executes_rerun_and_reconciles_to_completion(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Design §8.2 over HTTP: user confirmation is the mutation gate — the
    confirm endpoint must execute through the request-independent rerun
    executor (child chain/fork/run), and the reconcile endpoint must complete
    the operation record with deterministic verification once the child run is
    terminal. Idempotent on repeat."""
    from workbench.agent.orchestrator import WorkbenchOrchestrator

    _configure_proposals(monkeypatch)

    with TestClient(app) as client:
        project, parent_run_id, model_node_id, node_hash = _proposal_parent(client, tmp_path)
        fingerprint = _proposal_fingerprint(project, parent_run_id, model_node_id, node_hash, "test-confirm")
        ProposingAdapter.proposal_arguments = {
            "operation_id": "model.rerun",
            "target": node_target(parent_run_id, model_node_id, node_hash, node_hash),
            "preconditions": node_conditions(
                "node-operation-context/v1", fingerprint, parent_run_id, "active_head_contains_node",
            ),
            "changes": {"covariance": {"old": "robust", "new": "unadjusted"}},
            "evidence_refs": ["diagnostic:none"],
            "expected_effect": ["standard errors change"],
            "risks": ["nonrobust SEs under heteroskedasticity"],
        }

        session_id = _create_chain(client, project.root, parent_run_id).json()["session_id"]
        turn = client.post(
            f"/agent/sessions/{session_id}/turns",
            params={"project_root": str(project.root)},
            json={"question": "请提议把 covariance 改为 unadjusted。"},
        )
        assert turn.status_code == 200
        proposals = turn.json()["session"]["proposals"]
        assert len(proposals) == 1
        proposal = proposals[0]
        assert proposal["status"] == "pending"

        confirmed = _confirm(client, project.root, session_id, proposal, parent_run_id)
        assert confirmed.status_code == 200
        operation = confirmed.json()["operation"]
        # Confirmation EXECUTES: the child run is submitted through the
        # request-independent rerun service before the response returns.
        assert operation["status"] == "running"
        assert operation["execution"]["execution_key"].startswith("exec_")
        child_run_id = operation["outputs"]["target_run_id"]
        assert operation["execution"]["bindings"]["child_run_id"] == child_run_id
        assert child_run_id and child_run_id != parent_run_id
        child_inputs = json.loads(
            (project.root / "runs" / child_run_id / "run_inputs.json").read_text()
        )
        assert child_inputs["rerun_of"] == parent_run_id
        assert child_inputs["workbench_context"]["proposal_id"] == proposal["proposal_id"]
        assert child_inputs["form"]["covariance"] == "unadjusted"

        _await_completed(client, project, child_run_id)

        record_id = operation["record_id"]
        reconciled = client.post(
            f"/agent/sessions/{session_id}/operations/{record_id}/reconcile",
            params={"project_root": str(project.root)},
        )
        assert reconciled.status_code == 200
        final = reconciled.json()["operation"]
        assert final["status"] == "completed"
        assert final["verification"]
        async def terminal_execution_must_not_restart(*args, **kwargs):
            raise AssertionError("Terminal reconciliation must not append an observation or execute again")

        monkeypatch.setattr(WorkbenchOrchestrator, "execute_confirmed_operation", terminal_execution_must_not_restart)
        again = client.post(
            f"/agent/sessions/{session_id}/operations/{record_id}/reconcile",
            params={"project_root": str(project.root)},
        )
        assert again.status_code == 200
        assert again.json()["operation"] == final

        unknown = client.post(
            f"/agent/sessions/{session_id}/operations/oprec_missing/reconcile",
            params={"project_root": str(project.root)},
        )
        assert unknown.status_code == 404


def test_proposal_canonicalizes_model_supplied_target_references(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Design §5.3: the model supplies REFERENCES; the backend re-derives the
    canonical node_hash / forest_node_key / fingerprint / owner_resolution.
    Live DeepSeek copied the forest projection key (`<hash>::<node_id>`) from
    the UI packet, which the rerun validator correctly rejects at execution —
    the proposal must be canonicalized at creation instead of failing later."""
    _configure_proposals(monkeypatch)

    with TestClient(app) as client:
        project, parent_run_id, model_node_id, node_hash = _proposal_parent(client, tmp_path)

        # The model hands back UI-projection references, not canonical ones.
        ProposingAdapter.proposal_arguments = {
            "operation_id": "model.rerun",
            "target": node_target(parent_run_id, model_node_id, node_hash, f"{node_hash}::{model_node_id}"),
            "preconditions": node_conditions(
                "node-operation-context/v1", "made-up-by-model", parent_run_id, "selected_run_hint",
            ),
            "changes": {"covariance": {"old": "robust", "new": "unadjusted"}},
            "evidence_refs": [],
            "expected_effect": [],
            "risks": [],
        }
        session_id = _create_chain(client, project.root, parent_run_id).json()["session_id"]
        turn = project_request(
            client.post, f"/agent/sessions/{session_id}/turns", project.root, {"question": "提议改 covariance。"})
        assert turn.status_code == 200
        proposal = turn.json()["session"]["proposals"][0]
        assert proposal["target"]["forest_node_key"] == node_hash
        assert proposal["target"]["node_hash"] == node_hash
        assert proposal["preconditions"]["context_fingerprint"].startswith("nocv1:")
        assert proposal["preconditions"]["owner_resolution"] == "active_head_contains_node"


@pytest.mark.parametrize("operation_id", ["metadata.edit", "model.rerun"])
def test_metadata_for_a_column_outside_the_model_goes_through_metadata_edit(
    tmp_path: Path,
    monkeypatch,
    operation_id: str,
) -> None:
    """Declaring `region` nominal is legitimate metadata even though region is
    not in the model. model.rerun still refuses it (the D1 guard against
    implying region joins the model) and names metadata.edit; metadata.edit
    records it through the same confirmation, rerun and reconciliation."""
    _configure_proposals(monkeypatch)

    with TestClient(app) as client:
        project, parent_run_id, model_node_id, node_hash = _proposal_parent(client, tmp_path, metadata=True)
        fingerprint = _proposal_fingerprint(project, parent_run_id, model_node_id, node_hash, "test-metadata")
        ProposingAdapter.proposal_arguments = {
            "operation_id": operation_id,
            "target": node_target(parent_run_id, model_node_id, node_hash, node_hash),
            "preconditions": node_conditions(
                "node-operation-context/v1", fingerprint, parent_run_id, "active_head_contains_node",
            ),
            "changes": {"labels": {"measurement_level": {"region": "nominal"}}},
            "evidence_refs": ["schema:region"],
            "expected_effect": ["region is declared nominal"],
            "risks": ["re-estimates the run"],
        }
        session_id = _create_chain(client, project.root, parent_run_id).json()["session_id"]
        turn = project_request(
            client.post, f"/agent/sessions/{session_id}/turns", project.root, {"question": "把 region 标记为名义变量"})
        assert turn.status_code == 200
        proposals = turn.json()["session"]["proposals"]

        if operation_id == "model.rerun":
            assert proposals == []
            transcript = json.dumps(
                [entry.payload for entry in JsonlSessionRepository(project.root / "workbench").get_branch(session_id)],
                ensure_ascii=False,
            )
            assert "RERUN_HAS_NO_MODEL_EFFECT" in transcript and "metadata.edit" in transcript
            return

        proposal = proposals[0]
        confirmed = _confirm(client, project.root, session_id, proposal, parent_run_id)
        assert_status(confirmed, 200)
        operation = confirmed.json()["operation"]
        child_run_id = operation["outputs"]["target_run_id"]
        child_form = json.loads((project.root / "runs" / child_run_id / "run_inputs.json").read_text())["form"]
        assert child_form["labels"]["measurement_level"] == {"region": "nominal"}
        _await_completed(client, project, child_run_id)
        reconciled = client.post(
            f"/agent/sessions/{session_id}/operations/{operation['record_id']}/reconcile",
            params={"project_root": str(project.root)},
        )
        assert reconciled.status_code == 200
        assert reconciled.json()["operation"]["status"] == "completed"


def test_a_main_session_sees_runs_made_after_it_started(tmp_path) -> None:
    # The overview was written once at creation, so a run made later (a
    # metadata edit, a rerun) was invisible and the Agent read the old run.
    from workbench.agent.context import ContextBuilder
    from workbench.agent.session import JsonlSessionRepository
    from workbench.http.agent_routes import _refresh_main_context

    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("main-1", chain_id="project:p", role="main")
    first = {"packet_version": "global", "heads": ["run-old"]}
    _refresh_main_context(repository, "main-1", first)
    _refresh_main_context(repository, "main-1", first)  # unchanged: nothing appended
    _refresh_main_context(repository, "main-1", {"packet_version": "global", "heads": ["run-old", "run-new"]})
    # A new run inside an existing family leaves the declared fingerprint alone.
    _refresh_main_context(
        repository, "main-1",
        {"packet_version": "global", "context_fingerprint": "heads:a", "run_count": 2},
    )
    _refresh_main_context(
        repository, "main-1",
        {"packet_version": "global", "context_fingerprint": "heads:a", "run_count": 3},
    )

    contexts = [m for m in ContextBuilder(repository).build("main-1").messages if m.get("name") == "workbench_context"]
    assert len(contexts) == 1
    assert '"run_count":3' in contexts[0]["content"] and "supersedes" in contexts[0]["content"]
    # Projection replaces stale snapshots, while append-only audit history
    # retains every distinct context as originally recorded.
    recorded = [entry.payload for entry in repository.get_branch("main-1")
                if entry.entry_type == "custom_message"
                and entry.payload.get("name") == "workbench_context"]
    assert len(recorded) == 4
    assert '"run-old"' in recorded[0]["content"]
    assert '"run-new"' in recorded[1]["content"]
    assert '"run_count":2' in recorded[2]["content"]
    assert recorded[3]["content"] == contexts[0]["content"]


def test_two_turns_sent_at_once_to_one_session_run_one_and_refuse_the_other(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Found by the chaos evaluation: the in-progress check and the
    registration of the running turn were separate steps, so two turns sent
    together both passed the check and wrote one session concurrently."""

    import time
    from threading import Barrier, Thread

    def slow_config() -> LLMConfig:
        time.sleep(0.3)  # widen the window between the check and the start
        return _config()

    monkeypatch.setattr(agent_route_runtime, "load_llm_config", slow_config)
    monkeypatch.setattr(agent_route_runtime, "OpenAICompatibleModelAdapter", FakeAgentAdapter)
    project_root = _empty_project(tmp_path)

    # Without the context manager every request gets its own event loop and
    # thread, so the two turns really overlap.
    client = TestClient(app)
    created = client.post(
        "/agent/sessions",
        params={"project_root": str(project_root)},
        json={"role": "chain", "chain_id": "chain-a", "run_id": "run-a", "context_packet": _context_packet()},
    )
    session_id = created.json()["session_id"]
    barrier = Barrier(2)
    statuses: list[int] = []

    def send() -> None:
        barrier.wait()
        response = project_request(
            client.post, f"/agent/sessions/{session_id}/turns", project_root, {"question": "看一下模型"})
        statuses.append(response.status_code)

    threads = [Thread(target=send) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    after = project_request(client.post, f"/agent/sessions/{session_id}/turns", project_root, {"question": "再看一下"})

    assert sorted(statuses) == [200, 409]
    assert after.status_code == 200


def test_agent_turn_policy_preserves_old_requests_and_rejects_unknown_authority():
    from pydantic import ValidationError
    from workbench.http.agent_routes import AgentTurnRequest
    assert AgentTurnRequest(question="Inspect").execution_policy == "auto_read_only"
    with pytest.raises(ValidationError):
        AgentTurnRequest(question="Inspect", execution_policy="execute_everything")
