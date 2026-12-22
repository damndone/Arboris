"""The project's Agent conversations: list, rename, archive, delete."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from workbench.agent.events import AgentEventStream
from workbench.agent.session import EntryRef, JsonlSessionRepository


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    repository = JsonlSessionRepository(root / "workbench")
    events = AgentEventStream(root / "workbench")
    for session_id, question, focus in [
        ("agent_chain_a", "## Is the education effect robust?\nmore", {"kind": "node", "id": "n1", "label": "ols_robust"}),
        ("agent_main_b", "Summarize the project", {"kind": "project", "id": "p", "label": "Global Agent · 2 runs · 1 families"}),
    ]:
        repository.create_session(session_id, chain_id="chain:r1", role=session_id.split("_")[1])
        if focus:
            repository.append(session_id, "custom_message", {"audience": "model", "name": "workbench_agent_focus",
                                                             "content": "Focus", "metadata": {"focus": focus}})
        repository.append(session_id, "message", {"role": "user", "content": question})
        repository.append(session_id, "message", {"role": "assistant", "content": "answer"})
        events.emit(session_id, "message_end", {})
    repository.create_session("agent_main_empty", chain_id="c", role="main")
    return root


def client():
    from workbench.api import app

    return TestClient(app, base_url="http://127.0.0.1:8000")


def listing(root, **params):
    return client().get("/agent/conversations", params={"project_root": str(root), **params}).json()["conversations"]


def test_conversations_are_listed_with_title_and_what_they_are_about(project):
    items = {item["session_id"]: item for item in listing(project)}
    assert set(items) == {"agent_chain_a", "agent_main_b"}  # nobody wrote in the empty one
    assert items["agent_chain_a"]["title"] == "Is the education effect robust?"
    assert items["agent_chain_a"]["about"] == "ols_robust" and items["agent_main_b"]["about"] == "Project"
    assert items["agent_chain_a"]["messages"] == 2 and items["agent_chain_a"]["archived"] is False


def test_rename_archive_and_restore(project):
    http = client()
    params = {"project_root": str(project)}
    renamed = http.patch("/agent/conversations/agent_chain_a", params=params, json={"title": "Robustness"}).json()
    assert renamed["title"] == "Robustness" and renamed["titled"] is True
    http.patch("/agent/conversations/agent_chain_a", params=params, json={"archived": True})
    assert [item["session_id"] for item in listing(project)] == ["agent_main_b"]
    archived = [item for item in listing(project, include_archived=True) if item["archived"]]
    assert [item["session_id"] for item in archived] == ["agent_chain_a"]
    restored = http.patch("/agent/conversations/agent_chain_a", params=params, json={"archived": False, "title": ""}).json()
    assert restored["archived"] is False and restored["title"] == "Is the education effect robust?"


def test_delete_removes_the_conversation_and_its_events_only(project):
    http = client()
    sessions = project / "workbench" / "agent-sessions"
    (project / "workbench" / "operation-ledger.jsonl").write_text("{}\n")
    response = http.delete("/agent/conversations/agent_main_b", params={"project_root": str(project)})
    assert response.json() == {"session_id": "agent_main_b", "deleted": True}
    assert not (sessions / "agent_main_b.jsonl").exists() and not (sessions / "agent_main_b.meta.json").exists()
    assert not (project / "workbench" / "agent-events" / "agent_main_b.jsonl").exists()
    assert (project / "workbench" / "operation-ledger.jsonl").exists()
    assert http.get("/agent/sessions/agent_main_b", params={"project_root": str(project)}).status_code == 404


def test_changed_event_owner_keeps_both_conversation_and_evidence(project):
    root = project / "workbench"
    events = root / "agent-events"
    other = root / "unrelated"
    events.rename(other)
    events.symlink_to(other, target_is_directory=True)
    before = {path: path.read_bytes() for path in root.rglob("*.json*") if path.is_file()}
    response = client().delete("/agent/conversations/agent_main_b", params={"project_root": str(project)})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "AGENT_CONVERSATION_CHANGED"
    assert before == {path: path.read_bytes() for path in before}


def test_a_conversation_others_continue_from_is_not_deleted(project):
    repository = JsonlSessionRepository(project / "workbench")
    first = repository.get_branch("agent_chain_a")[1]
    repository.create_session("agent_chain_fork", chain_id="chain:r1", role="chain",
                              inherited_parent_ref=EntryRef("agent_chain_a", first.entry_id))
    response = client().delete("/agent/conversations/agent_chain_a", params={"project_root": str(project)})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "AGENT_CONVERSATION_HAS_BRANCHES"
    assert (project / "workbench" / "agent-sessions" / "agent_chain_a.jsonl").exists()


def test_a_running_conversation_is_not_deleted(project):
    JsonlSessionRepository(project / "workbench").update_status("agent_main_b", "running")
    response = client().delete("/agent/conversations/agent_main_b", params={"project_root": str(project)})
    assert response.status_code == 409

def test_local_title_uses_the_request_not_the_preamble_or_output_format():
    from workbench.agent.conversations import _title_from
    assert _title_from("I have a spreadsheet.\nPlease compare income by region. Please round to two places.") == "compare income by region"
    assert _title_from("这是上周整理的数据。\n请帮我分析不同城市的收入差异。") == "分析不同城市的收入差异"
    assert _title_from("Survey extract\nWhat affects the probability of employment?\nReply briefly.") == "What affects the probability of employment?"
    assert len(_title_from("A" * 8000)) <= 60


def test_conversation_state_and_trash_are_distinct_from_archive(project):
    from workbench.agent.recall import conversation_index, read
    repository = JsonlSessionRepository(project / "workbench")
    sid = "agent_chain_a"
    endpoint = "/agent/conversations/" + sid
    params = {"project_root": str(project)}

    def activity():
        return next(item for item in listing(project) if item["session_id"] == sid)["activity"]

    assert activity() == "completed"
    repository.update_status(sid, "running")
    assert activity() == "working"
    assert client().patch(endpoint, params=params, json={"trashed": True}).status_code == 409
    repository.update_status(sid, "idle")
    repository.append(sid, "turn_state", {"stage": "terminal", "final_status": "blocked"})
    assert activity() == "failed", "Use the latest terminal record before displaying a green dot"
    repository.append(sid, "message", {"role": "assistant", "content": "Which period?", "stop_reason": "stop"})
    assert activity() == "waiting"
    repository.append(sid, "message", {"role": "assistant", "content": "Stopped", "stop_reason": "error"})
    assert activity() == "failed"
    response = client().patch(endpoint, params=params, json={"trashed": True})
    assert response.status_code == 200 and response.json()["trashed"] and not response.json()["archived"]
    assert all(item["session_id"] != sid for item in listing(project) + conversation_index(repository))
    with pytest.raises(KeyError):
        read(repository, sid)
    assert next(item for item in listing(project, include_archived=True) if item["session_id"] == sid)["trashed"]
    assert client().patch(endpoint, params=params, json={"trashed": False}).status_code == 200
    assert read(repository, sid)["messages"] and activity() == "failed"


def test_move_only_reorganizes_the_local_list_and_never_crosses_project_authority(project, tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_AGENT_RECOVERY_DIR", str(tmp_path / "index"))
    target = tmp_path / "other"
    target.mkdir()
    sid = "agent_chain_a"
    endpoint = f"/agent/conversations/{sid}/move"
    params = {"project_root": str(project)}
    request = {"destination_root": str(target)}
    repository = JsonlSessionRepository(project / "workbench")
    repository.update_status(sid, "running")
    assert client().post(endpoint, params=params, json=request).status_code == 409
    repository.update_status(sid, "idle")
    before = repository.get_metadata(sid)
    assert client().post(endpoint, params=params, json={"destination_root": str(tmp_path / "missing")}).status_code == 404
    original = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    assert client().post(endpoint, params=params, json=request).json() == {"session_id": sid}
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == original
    assert all(item["session_id"] != sid for item in listing(project))
    moved, = listing(target)
    assert moved["origin_root"] == str(project.resolve()) and moved["origin_session_id"] == sid
    assert repository.get_metadata(sid) == before
    assert client().get(f"/agent/sessions/{sid}", params=params).json()["conversation_title"] == moved["title"]
    assert not list(target.iterdir())
    assert client().get(f"/agent/sessions/{sid}", params={"project_root": str(target)}).status_code == 404
    target.rename(tmp_path / "disconnected")
    target.mkdir()
    assert not listing(target)
    assert any(item["session_id"] == sid for item in listing(project))
    assert client().post(endpoint, params=params, json={"destination_root": str(project)}).status_code == 200
    assert not listing(target)


def test_bad_placement_index_cannot_hide_local_conversations(project, tmp_path, monkeypatch):
    index = tmp_path / "index"
    monkeypatch.setenv("WORKBENCH_AGENT_RECOVERY_DIR", str(index))
    index.mkdir()
    (index / "conversation-locations").symlink_to(tmp_path / "unrelated")
    (tmp_path / "unrelated").mkdir()
    assert len(listing(project)) == 2, "Reject a substituted placement directory without hiding local sessions"
    response = client().post("/agent/conversations/agent_chain_a/move", params={"project_root": str(project)},
                             json={"destination_root": str(tmp_path / "unrelated")})
    assert response.status_code == 409 and not list((tmp_path / "unrelated").iterdir())
