"""Local MCP tools scoped to previewing declared intents on a single selected dataset."""

import argparse
import hmac
import json
import secrets
import sys

from jsonschema import Draft202012Validator

from .identity.root import validate_project_root
from .research_actions import next_actions

VERSION = "2025-11-25"
LINE_LIMIT = 1 << 20
STATUS = "arboris_status"
CAPABILITIES = "arboris_capabilities"
COMPOSE = "arboris_preview_compose"
ACTION_META = "arboris/nextActions"
IDENTITY = {"name": "arboris-research", "version": "1"}


def _frame(message):
    return json.dumps(message, allow_nan=False, separators=(",", ":")).encode() + b"\n"


def write_message(stream, message):
    frame = _frame(message)
    if len(frame) > LINE_LIMIT:
        raise ValueError("MCP message exceeds 1 MiB")
    stream.write(frame)
    stream.flush()


def _error(code, message):
    return {"error": {"code": code, "message": message}}


def _result(text, data=None):
    result = {"content": [{"type": "text", "text": text}], "isError": data is None}
    if data is not None:
        result["structuredContent"] = data
    return {"result": result}


def _structured(data):
    return _result(json.dumps(data, separators=(",", ":")), data)


def _unique_fields(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Duplicate fields")
    return value


def _not_finite(_):
    raise ValueError("Expected finite numbers")


class ResearchServer:
    def __init__(self, project_root, target, catalog, preview, lookup):
        from .research_orchestration import COMPOSE_SCHEMA

        self.project = validate_project_root(project_root)
        self.target = dict(target)
        self.preview, self.lookup = preview, lookup
        self._connection_key = secrets.token_bytes(32)
        self.phase = "start"
        self.tools = {
            "arboris_preview_" + item["id"]: {
                "title": item["title"], "description": "Preview only. A person reviews the proposal in Workbench.",
                "inputSchema": item["schema"],
            }
            for item in catalog()
        }
        self.tools[STATUS] = {
            "description": "Check a preview from this connection without dataset values. Set _meta.arboris/nextActions to true for local follow-up options.",
            "inputSchema": {"type": "object", "properties": {"request_id": {"type": "string"}},
                            "required": ["request_id"], "additionalProperties": False},
        }
        self.tools[CAPABILITIES] = {
            "description": "Search static declarations in pages of 20. Request one capability ID for its binding schema.",
            "inputSchema": {"type": "object", "properties": {
                "query": {"type": "string"}, "offset": {"type": "integer", "minimum": 0},
                "capability": {"type": "string", "minLength": 1},
            }, "additionalProperties": False},
        }
        self.tools[COMPOSE] = {
            "description": "Preview goals on the selected dataset. Use arboris_capabilities for bindings. Review in Workbench.",
            "inputSchema": COMPOSE_SCHEMA,
        }

    def _preview_id(self, nonce):
        tag = hmac.digest(self._connection_key, nonce.encode("ascii"), "sha256").hex()
        return f"mcp-{nonce}-{tag}"

    def _issued_here(self, request_id):
        nonce = request_id.removeprefix("mcp-").partition("-")[0]
        return (len(nonce) == 32 and request_id.isascii()
                and hmac.compare_digest(request_id, self._preview_id(nonce)))

    def _call(self, params):
        from .research_orchestration import capability_page, verify_single_source

        name = params.get("name")
        if not isinstance(name, str) or name not in self.tools:
            return _error(-32602, "Unknown tool")
        args = params.get("arguments", {})
        schema = self.tools[name]["inputSchema"]
        if not isinstance(args, dict) or not Draft202012Validator(schema).is_valid(args):
            return _result("Use the declared fields from tools/list.")
        root = self.project.canonical_path
        try:
            if validate_project_root(root) != self.project:
                return _result("Project changed. Reconnect to the selected project.")
            if name == CAPABILITIES:
                return _structured(capability_page(**args))
            if name == STATUS:
                request_id = args["request_id"]
                if not self._issued_here(request_id):
                    return _result("Use a request ID from this connection.")
                receipt = self.lookup(root, request_id)
            else:
                if name == COMPOSE:
                    verify_single_source(args)
                request_id = self._preview_id(secrets.token_hex(16))
                receipt = self.preview(root, self.target, args, request_id)
            target = receipt["target"]
            if (receipt["request_id"] != request_id or target.get("run_id") != self.target["run_id"]
                    or target.get("node_ref") != self.target["node_id"]
                    or target.get("artifact_id") != self.target["artifact_id"]):
                return _result("The preview does not match this dataset.")
            data = {"request_id": request_id, "status": receipt["status"],
                    "steps": [{"step_id": step["step_id"], "operation_id": step["operation_id"]}
                              for step in receipt["steps"]]}
            if name != STATUS:
                data["review"] = "Enter the request ID in Analyze > Research on this dataset."
            meta = params.get("_meta")
            if isinstance(meta, dict) and meta.get(ACTION_META) is True:
                data["next_actions"] = next_actions(data["status"])
            return _structured(data)
        except Exception:
            return _result("Workbench refused the request. Check the selected dataset and bindings in Analyze.")

    def _handle(self, method, params):
        if not isinstance(params, dict):
            return _error(-32602, "Expected object parameters")
        if method == "ping":
            return {"result": {}}
        if method == "initialize" and self.phase == "start":
            version = params.get("protocolVersion")
            if (not isinstance(version, str) or not isinstance(params.get("clientInfo"), dict)
                    or not isinstance(params.get("capabilities"), dict)):
                return _error(-32602, "Invalid initialization")
            self.phase = "negotiated"
            return {"result": {"protocolVersion": version if version in ("2025-06-18", "2025-03-26") else VERSION,
                               "capabilities": {"tools": {}}, "serverInfo": IDENTITY}}
        if self.phase != "ready":
            return _error(-32600, "Initialize before requesting tools")
        if method == "tools/list":
            return {"result": {"tools": [{"name": key, **spec} for key, spec in self.tools.items()]}}
        if method == "tools/call":
            return self._call(params)
        return _error(-32601, "Method not found")

    def serve(self, reader, writer):
        invalid_response = _error(-32603, "Response exceeds 1 MiB or is invalid")
        while raw := reader.readline(LINE_LIMIT + 1):
            envelope = {"jsonrpc": "2.0", "id": None}
            if len(raw) > LINE_LIMIT:
                write_message(writer, envelope | _error(-32600, "Message exceeds 1 MiB"))
                return
            try:
                obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_not_finite)
            except (ValueError, RecursionError):
                write_message(writer, envelope | _error(-32700, "Invalid JSON"))
                continue
            if (not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0" or not isinstance(obj.get("method"), str)
                    or ("id" in obj and type(obj["id"]) not in (str, int))):
                write_message(writer, envelope | _error(-32600, "Invalid request"))
            elif "id" not in obj:
                if obj["method"] == "notifications/initialized" and self.phase == "negotiated":
                    self.phase = "ready"
            else:
                if isinstance(obj["id"], str) and len(_frame(envelope | invalid_response | {"id": obj["id"]})) > LINE_LIMIT:
                    write_message(writer, envelope | _error(-32600, "Request ID exceeds the response budget"))
                    continue
                envelope["id"] = obj["id"]
                response = self._handle(obj["method"], obj.get("params", {}))
                try:
                    write_message(writer, envelope | response)
                except ValueError:
                    write_message(writer, envelope | invalid_response)


def scope_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("project-root", "run-id", "node-id", "artifact-id"):
        parser.add_argument("--" + field, required=True)
    return parser


def main():
    args = scope_parser().parse_args()
    from .research_intents import catalog, preview
    from .services.manual_operations import research_status

    target = {"kind": "dataset_node", "run_id": args.run_id, "node_id": args.node_id, "artifact_id": args.artifact_id}
    ResearchServer(args.project_root, target, catalog, preview, research_status).serve(sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    main()
