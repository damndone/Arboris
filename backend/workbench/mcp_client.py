"""Client for scoped Arboris previews over local MCP stdio."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Lock

from .canonical import load_request_json
from .mcp_server import ACTION_META, CAPABILITIES, IDENTITY, LINE_LIMIT, VERSION, scope_parser, write_message
from .native_research_runtime import Protocol


class MCPClient:
    """Synchronous stdio client. The caller owns the two binary streams."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.sequence = 0
        self._wire = Lock()
        self.protocol = Protocol()
        info = self._request("initialize", {"protocolVersion": VERSION, "clientInfo": IDENTITY, "capabilities": {}})
        if info.get("protocolVersion") != VERSION or "tools" not in info.get("capabilities", {}):
            raise RuntimeError("The server did not negotiate tool support")
        write_message(self.writer, {"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _request(self, method, params):
        with self._wire:
            self.sequence += 1
            write_message(self.writer, {"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params})
            while line := self.reader.readline(LINE_LIMIT + 1):
                action, response = self.protocol.receive(line, expected=self.sequence)
                if action == Protocol.RESULT:
                    return response["result"]
                if action != Protocol.IGNORE:
                    raise RuntimeError("Invalid client action")
            raise RuntimeError("MCP server closed the connection")

    def list_tools(self):
        return self._request("tools/list", {})["tools"]

    def capabilities(self, *, query="", offset=0, capability=None):
        fields = {"query": query, "offset": offset}
        if capability is not None:
            fields["capability"] = capability
        return _tool_data(self.call_tool(CAPABILITIES, fields))

    def call_tool(self, name, arguments, *, next_actions=False):
        params = {"name": name, "arguments": arguments}
        if next_actions:
            params["_meta"] = {ACTION_META: True}
        return self._request("tools/call", params)


def _tool_data(result):
    if result.get("isError"):
        raise ValueError(result["content"][0]["text"])
    return result["structuredContent"]


@contextmanager
def connect(project_root: str, run_id: str, node_id: str, artifact_id: str):
    """Launch only the local Workbench module, with one fixed source for its lifetime."""
    command = [sys.executable, "-P", "-m", "workbench.mcp_server", "--project-root", project_root,
               "--run-id", run_id, "--node-id", node_id, "--artifact-id", artifact_id]
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as child:
        try:
            yield MCPClient(child.stdout, child.stdin)
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()


def main():
    parser = scope_parser()
    parser.description = __doc__
    parser.add_argument("action", choices=("list", "capabilities", "preview"))
    parser.add_argument("--query", default="", help="Search capability declarations.")
    parser.add_argument("--offset", type=int, default=0, help="Start the page at this index.")
    parser.add_argument("--capability", help="Get the binding schema for one capability ID.")
    parser.add_argument("--next-actions", action="store_true", help="Include the next local review action.")
    args = parser.parse_args()
    if args.action == "preview":
        raw = sys.stdin.buffer.read(LINE_LIMIT + 1)
        if len(raw) > LINE_LIMIT:
            parser.error("MCP message exceeds 1 MiB")
        try:
            intent = load_request_json(raw.decode())
        except (ValueError, RecursionError):
            parser.error("Supply valid UTF-8 JSON without duplicate fields or non-finite numbers.")
        if not isinstance(intent, dict) or not isinstance(intent.get("design"), str):
            parser.error("Supply a JSON object with a design on stdin.")
    with connect(args.project_root, args.run_id, args.node_id, args.artifact_id) as client:
        try:
            if args.action == "list":
                result = client.list_tools()
            elif args.action == "capabilities":
                result = client.capabilities(query=args.query, offset=args.offset, capability=args.capability)
            else:
                result = _tool_data(client.call_tool("arboris_preview_" + intent["design"], intent,
                                                     next_actions=args.next_actions))
        except (ValueError, RuntimeError) as error:
            parser.error(str(error))
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
