"""Exercise local MCP framing and the preview-only boundary with a transport fixture."""

import json
from io import BytesIO
from pathlib import Path
import subprocess
import sys

import pytest

from workbench.mcp_client import MCPClient
from workbench.mcp_server import LINE_LIMIT, VERSION, ResearchServer
from workbench.native_research_runtime import Protocol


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
    server = ResearchServer(tmp_path, TARGET, catalog, preview, lookup)
    bad, early, pong = _exchange(server, b"broken\n", b'{"jsonrpc":"2.0","id":5,"method":"tools/list"}\n',
                                 READY, b'{"jsonrpc":"2.0","id":6,"method":"ping"}\n')
    assert bad["error"]["code"] == -32700 and early["error"]["code"] == -32600
    assert pong == {"jsonrpc": "2.0", "id": 6, "result": {}}


def test_status_requires_an_unmodified_id_from_this_connection(tmp_path):
    first, second = (ResearchServer(tmp_path, TARGET, catalog, preview, lookup).connection() for _ in range(2))
    create = {"name": "arboris_preview_example", "arguments": DESIGN}
    request = first(create)["result"]["structuredContent"]["request_id"]
    first(create)

    def status(server, value):
        return server({"name": "arboris_status", "arguments": {"request_id": value}})["result"]

    assert status(second, request)["isError"]
    assert status(first, request[:-1] + ("0" if request[-1] != "0" else "1"))["isError"]
    assert status(first, request.replace("mcp-", "mcp-π", 1))["isError"]
    assert status(first, request)["structuredContent"]["status"] == "completed"


def _request(method, request_id, **params):
    return (json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
                       ensure_ascii=False, separators=(",", ":")) + "\n").encode()


START = _request("initialize", 1, clientInfo={}, capabilities={}, protocolVersion="2025-06-18")
READY = b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'


def _exchange(server, *lines):
    out = BytesIO()
    server.serve(BytesIO(b"".join(lines)), out)
    return list(map(json.loads, out.getvalue().splitlines()))


def test_server_reuse_does_not_transfer_initialization_or_access(tmp_path):
    looked_up = []
    server = ResearchServer(tmp_path, TARGET, catalog, preview, lambda *args: looked_up.append(args))
    call = _request("tools/call", 2, name="arboris_preview_example", arguments=DESIGN)
    _, result = _exchange(server, START, READY, call)
    previous = result["result"]["structuredContent"]["request_id"]
    early, = _exchange(server, call)
    assert early["error"]["code"] == -32600, "Bind negotiation to one pair of streams"
    _, denied = _exchange(server, START, READY, _request("tools/call", 2, name="arboris_status",
                                                         arguments={"request_id": previous}))
    assert "this connection" in denied["result"]["content"][0]["text"] and not looked_up


def test_preview_requires_room_for_its_receipt_before_submission(tmp_path):
    calls = []
    server = ResearchServer(tmp_path, TARGET, catalog, lambda *args: calls.append(args) or preview(*args), lookup)
    call = _request("tools/call", "汉" * ((LINE_LIMIT - 200) // 6), name="arboris_preview_example", arguments=DESIGN)
    _, denied, pong = _exchange(server, START, READY, call, _request("ping", 3))
    assert denied["error"]["code"] == -32603 and pong["result"] == {}
    assert not calls, "Require space for a review ID before creating a preview"


def test_short_review_includes_the_id_in_text_and_structured_output(tmp_path):
    calls = []
    server = ResearchServer(tmp_path, TARGET, catalog, lambda *args: calls.append(args) or preview(*args), lookup)
    rpc_id = "汉" * ((LINE_LIMIT - 570) // 6)
    call = _request("tools/call", rpc_id, name="arboris_preview_example", arguments=DESIGN)
    _, reply, pong = _exchange(server, START, READY, call, _request("ping", 3))
    assert len(calls) == 1 and reply["id"] == rpc_id and pong["result"] == {}
    result = reply["result"]
    data = result["structuredContent"]
    assert "steps" not in data and data["request_id"] == calls[0][-1] and "Review MCP preview" in data["review"]
    assert json.loads(result["content"][0]["text"]) == data


def test_failed_write_does_not_start_a_second_reply(tmp_path):
    class Writer(BytesIO):
        count = 0

        def write(self, data):
            self.count += 1
            if self.count == 1:
                return super().write(data)
            super().write(data[:20])
            if self.count > 2:
                pytest.fail("Never begin a fallback frame after writing any part of a reply")
            raise ValueError("interrupted")

    server = ResearchServer(tmp_path, TARGET, catalog, preview, lookup)
    with pytest.raises(ValueError, match="interrupted"):
        server.serve(BytesIO(START + READY + _request("tools/list", 2)), Writer())


def test_native_response_rejects_ambiguous_ids_and_duplicates():
    protocol = Protocol()
    line = b'{"jsonrpc":"2.0","id":1,"result":{}}'
    for expected in (True, -1, 2**64, 2**64 + 1):
        with pytest.raises(ValueError):
            protocol.receive(line, expected=expected)
    for bad in (line + b'{}', line.replace(b'{}', b'{"x":0,"\\u0078":1}'), b' ' * LINE_LIMIT + line):
        with pytest.raises(RuntimeError):
            protocol.receive(bad, expected=1)
    with pytest.raises(RuntimeError, match="mismatch"):
        protocol.receive(line, expected=2)
    assert protocol.receive(line, expected=1)[1]["result"] == {}


def test_protocol_returns_typed_calls_and_results_without_a_second_json_decoder(monkeypatch, tmp_path):
    import math
    args = b'{"z":"\\u0000\\u2603","a":[-0,-0.0,18446744073709551617,-9223372036854775817,true,false,null,{},[],5e-324]}'
    values = json.loads(args)
    protocol = Protocol()
    protocol.receive(START)
    protocol.receive(READY)
    call = b'{"method":"tools/call","jsonrpc":"2.0","id":"ab","params":' + args + b'}\n'
    reply = b'{"jsonrpc":"2.0","id":1,"result":' + args + b'}\n'
    for kind, result in (protocol.receive(call), protocol.receive(reply, expected=1)):
        assert kind in (Protocol.CALL, Protocol.RESULT) and isinstance(result, dict)
        data = result["params"] if kind == Protocol.CALL else result["result"]
        assert list(data) == ["z", "a"] and data == values
        assert list(map(type, data["a"])) == list(map(type, values["a"]))
        assert math.copysign(1, data["a"][1]) == -1
    hello = Protocol().receive(START.replace(b"2025-06-18", VERSION.encode()))[1]
    client = MCPClient(BytesIO(hello + reply.replace(b'"id":1', b'"id":2')), BytesIO())
    server = ResearchServer(tmp_path, TARGET, catalog, preview, lookup)
    monkeypatch.setattr(json, "loads", lambda *_a, **_kw: pytest.fail("Use the native typed frame"))
    assert client._request("ping", {}) == values
    server.serve(BytesIO(START + READY + _request("tools/list", 2) + call), BytesIO())


def test_native_frame_limits_and_recovery(tmp_path):
    server = ResearchServer(tmp_path, TARGET, catalog, preview, lookup)
    ping = _request("ping", 2)
    exact = b" " * (LINE_LIMIT - len(ping)) + ping
    for suffix in (b'{"x":1,"\\u0078":2}', b"1e500", b"[" * 130 + b"]" * 130, b'"\\ud800"'):
        bad = b'{"jsonrpc":"2.0","method":"tools/call","id":2,"params":{"nested":' + suffix + b'}}\n'
        reject, pong = _exchange(server, bad, ping)
        assert reject["error"]["code"] == -32700 and pong["result"] == {}
    for key in (b"-0", b"18446744073709551617", b"true"):
        refused, = _exchange(server, ping.replace(b'"id":2', b'"id":' + key))
        assert refused["error"]["code"] == -32600
    trailing, pong, too_long = _exchange(server, ping[:-1] + b'{}\n', exact, b" " + exact, ping)
    assert trailing["error"]["code"] == -32700 and pong["result"] == {} and too_long["error"]["code"] == -32600


if __name__ == "__main__":
    ResearchServer(Path(sys.argv[1]), TARGET, catalog, preview, lookup).serve(sys.stdin.buffer, sys.stdout.buffer)
