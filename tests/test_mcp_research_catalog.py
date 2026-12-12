"""Local discovery and single-source previews share the public research contracts."""

from io import BytesIO
import json
import subprocess
import sys

import pytest

from tests.test_research_intents import data, design_fixture
from workbench.mcp_client import connect
from workbench.mcp_server import LINE_LIMIT, ResearchServer, write_message
from workbench.research_intents import catalog, lookup


CAPABILITY = "statistical.explore"
BINDINGS = {"operation": "summarize", "selected_columns": ["deposits"], "options": {}}


def compose(**changes):
    return {"design": "compose", "goals": [{"capability": CAPABILITY, "bindings": {**BINDINGS, **changes}}]}


def test_discover_static_pages_and_request_one_schema_without_reading_data(tmp_path):
    root = str(tmp_path)
    with connect(root, "unavailable", "stage:source", "unavailable") as client:
        tools = {tool["name"]: tool["inputSchema"] for tool in client.list_tools()}
        assert {"arboris_preview_" + item["id"] for item in catalog()} <= tools.keys()
        assert {"arboris_capabilities", "arboris_preview_compose", "arboris_status"} <= tools.keys()
        assert CAPABILITY not in json.dumps(tools), "Send the binding schema only on demand"
        page = client.capabilities()
        assert len(page["items"]) == 20 < page["total"]
        following = client.capabilities(offset=20)
        assert {item["id"] for item in page["items"]}.isdisjoint(item["id"] for item in following["items"])
        assert all("schema" not in item for item in page["items"])
        assert client.capabilities(offset=page["total"])["items"] == []
        assert CAPABILITY in {item["id"] for item in client.capabilities(query=CAPABILITY)["items"]}
        detail, = client.capabilities(capability=CAPABILITY)["items"]
        assert detail["id"] == CAPABILITY and detail["route"] == "workflow"
        assert detail["summary"] and detail["schema"]
        assert root not in json.dumps(detail)
        separate, = client.capabilities(capability="code.execute")["items"]
        assert separate["route"] == "dedicated" and separate["reason"] and "schema" not in separate
        for args in ({"offset": -1}, {"offset": True}, {"query": []}, {"project_root": root}):
            reply = client.call_tool("arboris_capabilities", args)
            assert reply["isError"] and root not in json.dumps(reply)


def test_compose_uses_the_real_local_review_and_keeps_status_connection_scoped(tmp_path, monkeypatch):
    case = design_fixture(tmp_path, monkeypatch, data())
    root = str(case.project_root)
    scope = (root, case.run_id, "stage:source", case.artifact_id)
    with connect(*scope) as client:
        invalid = client.call_tool("arboris_preview_compose", compose(selected_columns=["private_missing"]))
        assert invalid["isError"] and "private_missing" not in json.dumps(invalid)
        response = client.call_tool("arboris_preview_compose", compose(), next_actions=True)
        assert not response["isError"], response
        draft = response["structuredContent"]
        assert draft["status"] == "awaiting_confirmation" and draft["next_actions"] == ["review_in_workbench"]
        assert set(draft) == {"request_id", "status", "steps", "review", "next_actions"}
        assert len(draft["steps"]) == 1 and draft["steps"][0]["operation_id"] == CAPABILITY
        assert set(draft["steps"][0]) == {"step_id", "operation_id"}
        ref = {"request_id": draft["request_id"]}
        review = lookup(root, draft["request_id"])
        assert review["confirmation_required"] and not review["operation_record_id"]
        assert review["steps"][0]["spec"]["selected_columns"] == ["deposits"]
        status = client.call_tool("arboris_status", ref)
        assert status["structuredContent"] == {key: draft[key] for key in ("request_id", "steps", "status")}
        for secret in (root, "deposits", review["fingerprint"], review["preview_id"]):
            assert secret not in json.dumps([response, status])
        for name in ("arboris_confirm", "arboris_execute"):
            with pytest.raises(RuntimeError, match="Unknown tool"):
                client.call_tool(name, ref)
    with connect(*scope) as other:
        assert other.call_tool("arboris_status", ref)["isError"]
    assert not case.orchestrator.operation_store.list_records()


def test_reject_other_sources_before_creating_a_preview(tmp_path):
    attempted = []
    server = ResearchServer(tmp_path, {}, catalog, lambda *args: attempted.append(args), None)
    for intent in (compose(source={"run_id": "private"}), compose(model_run_id="private"),
                   compose(options={"nested": [{"run_id": "private"}]}),
                   compose(options={"bindings": {"input_path": "private"}}),
                   {"design": "compose", "goals": [{"capability": "code.execute", "bindings": {}}]},
                   dict(compose(), mode="confirm"), dict(compose(), target={"run_id": "private"})):
        response = server._call({"name": "arboris_preview_compose", "arguments": intent})
        assert response["result"]["isError"] and "private" not in json.dumps(response)
    assert not attempted, "Verify single-source bindings before handing an intent to local preview"


def test_cli_discovers_a_binding_contract(tmp_path):
    result = subprocess.run([sys.executable, "-P", "-m", "workbench.mcp_client", "--project-root", str(tmp_path),
                             "--run-id", "r", "--node-id", "stage:source", "--artifact-id", "a",
                             "capabilities", "--capability", CAPABILITY], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    item, = json.loads(result.stdout)["items"]
    assert item["id"] == CAPABILITY and item["schema"]


def test_refuse_oversize_messages_before_writing_a_partial_frame():
    output = BytesIO()
    with pytest.raises(ValueError, match="1 MiB"):
        write_message(output, {"query": "x" * LINE_LIMIT})
    assert not output.getvalue()


def test_oversized_response_id_does_not_end_the_connection(tmp_path):
    server = ResearchServer(tmp_path, {}, catalog, None, None)
    request = {"jsonrpc": "2.0", "method": "tools/list", "id": "x" * (LINE_LIMIT - 60)}
    lines = BytesIO()
    write_message(lines, request)
    write_message(lines, {"jsonrpc": "2.0", "method": "ping", "id": 2})
    lines.seek(0)
    output = BytesIO()
    server.serve(lines, output)
    refused, pong = map(json.loads, output.getvalue().splitlines())
    assert "error" in refused and pong["result"] == {}
