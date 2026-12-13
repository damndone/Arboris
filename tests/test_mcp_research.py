"""Exercise local MCP framing and the preview-only boundary with a transport fixture."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

from workbench.mcp_client import MCPClient
from workbench.mcp_server import ResearchServer


DESIGN = {"design": "example", "outcome": "cost"}
TARGET = {"kind": "dataset_node", "run_id": "r", "node_id": "stage:cleaned", "artifact_id": "d"}


def catalog():
    return [{"id": "example", "title": "Example", "schema": {
        "type": "object", "properties": {"design": {"const": "example"}, "outcome": {"type": "string"}},
        "required": ["design", "outcome"], "additionalProperties": False}}]


def receipt(request_id, status):
    return {"request_id": request_id, "target": {"run_id": "r", "node_ref": "stage:cleaned", "artifact_id": "d"},
            "fingerprint": "private", "preview_id": "private", "status": status,
            "steps": [{"step_id": "fit", "operation_id": "model.genesis", "spec": {"data": "private"}}]}


def preview(root, target, intent, request_id):
    assert target == TARGET and intent == DESIGN
    return receipt(request_id, "awaiting_confirmation")


def lookup(root, request_id):
    return receipt(request_id, "completed")


def test_stdio_negotiation_preview_and_session_scoped_status(tmp_path):
    with subprocess.Popen([sys.executable, "-B", str(Path(__file__)), str(tmp_path)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        try:
            client = MCPClient(process.stdout, process.stdin)
            tools = client.list_tools()
            assert [item["name"] for item in tools] == [
                "arboris_preview_example", "arboris_status", "arboris_capabilities", "arboris_preview_compose"]
            assert tools[0]["inputSchema"] == catalog()[0]["schema"]
            assert client.call_tool("arboris_status", {"request_id": "foreign"})["isError"]
            assert client.call_tool(tools[0]["name"], {**DESIGN, "target": TARGET})["isError"]
            assert client.call_tool(tools[0]["name"], {**DESIGN, "design": "other"})["isError"]
            with pytest.raises(RuntimeError, match="Unknown tool"):
                client.call_tool("confirm", {})
            result = client.call_tool(tools[0]["name"], DESIGN)
            assert not result["isError"] and "private" not in json.dumps(result)
            assert "cost" not in json.dumps(result)
            data = result["structuredContent"]
            assert data["status"] == "awaiting_confirmation"
            assert data["steps"] == [{"step_id": "fit", "operation_id": "model.genesis"}]
            checked = client.call_tool("arboris_status", {"request_id": data["request_id"]})
            assert checked["structuredContent"]["status"] == "completed"
            assert "private" not in json.dumps(checked)
        finally:
            process.stdin.close()
            process.wait(timeout=8)
        assert process.returncode == 0


def test_uninitialized_and_malformed_requests_do_not_create_previews(tmp_path):
    from io import BytesIO
    messages = BytesIO(b'broken\n{"jsonrpc":"2.0","id":5,"method":"tools/list"}\n'
                       b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
                       b'{"jsonrpc":"2.0","id":6,"method":"ping"}\n')
    replies = BytesIO()
    ResearchServer(tmp_path, TARGET, catalog, preview, lookup).serve(messages, replies)
    bad, early, pong = map(json.loads, replies.getvalue().splitlines())
    assert bad["error"]["code"] == -32700 and early["error"]["code"] == -32600
    assert pong == {"jsonrpc": "2.0", "id": 6, "result": {}}


def test_status_requires_an_unmodified_id_from_this_connection(tmp_path):
    first, second = (ResearchServer(tmp_path, TARGET, catalog, preview, lookup) for _ in range(2))
    create = {"name": "arboris_preview_example", "arguments": DESIGN}
    request = first._call(create)["result"]["structuredContent"]["request_id"]
    first._call(create)

    def status(server, value):
        return server._call({"name": "arboris_status", "arguments": {"request_id": value}})["result"]

    assert status(second, request)["isError"]
    assert status(first, request[:-1] + ("0" if request[-1] != "0" else "1"))["isError"]
    assert status(first, request.replace("mcp-", "mcp-π", 1))["isError"]
    assert status(first, request)["structuredContent"]["status"] == "completed"


if __name__ == "__main__":
    ResearchServer(Path(sys.argv[1]), TARGET, catalog, preview, lookup).serve(sys.stdin.buffer, sys.stdout.buffer)
