"""Local MCP tools scoped to previewing declared intents on a single selected dataset."""

import argparse
from functools import partial
import hmac
import json
import secrets
import sys

from jsonschema import Draft202012Validator

from .identity.root import validate_project_root
from .native_research_runtime import Protocol, contract
from .research_actions import next_actions

VERSION = contract()["version"]
LINE_LIMIT = contract()["line_limit"]
STATUS = "arboris_status"
CAPABILITIES = "arboris_capabilities"
COMPOSE = "arboris_preview_compose"
ACTION_META = "arboris/nextActions"
IDENTITY = contract()["identity"]
REVIEW = "Enter the request ID in Add step > Research > Review MCP preview on this dataset."


def _frame(message):
    return json.dumps(message, allow_nan=False, separators=(",", ":")).encode() + b"\n"


def _checked_frame(message):
    frame = _frame(message)
    if len(frame) > LINE_LIMIT:
        raise ValueError("MCP message exceeds 1 MiB")
    return frame


def write_message(stream, message):
    stream.write(_checked_frame(message))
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


def _review_notice(request_id):
    return _structured({"request_id": request_id, "review": REVIEW})


class ResearchServer:
    def __init__(self, project_root, target, catalog, preview, lookup):
        from .research_orchestration import COMPOSE_SCHEMA

        self.project = validate_project_root(project_root)
        self.target = dict(target)
        self.preview, self.lookup = preview, lookup
        self.validators = {}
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

    def _validator(self, name):
        if name not in self.validators:
            self.validators[name] = Draft202012Validator(self.tools[name]["inputSchema"])
        return self.validators[name]

    def connection(self):
        key = secrets.token_bytes(32)

        def preview_id(nonce):
            tag = hmac.digest(key, nonce.encode("ascii"), "sha256").hex()
            return f"mcp-{nonce}-{tag}"

        return partial(self._call, preview_id)

    def _call(self, preview_id, params, rpc_id=None):
        from .research_orchestration import capability_page, verify_single_source

        name = params.get("name")
        if not isinstance(name, str) or name not in self.tools:
            return _error(-32602, "Unknown tool")
        args = params.get("arguments", {})
        if not isinstance(args, dict) or not self._validator(name).is_valid(args):
            return _result("Use the declared fields from tools/list.")
        root = self.project.canonical_path
        try:
            if validate_project_root(root) != self.project:
                return _result("Project changed. Reconnect to the selected project.")
            if name == CAPABILITIES:
                return _structured(capability_page(**args))
            if name == STATUS:
                request_id = args["request_id"]
                nonce = request_id.removeprefix("mcp-").partition("-")[0]
                if not (len(nonce) == 32 and request_id.isascii() and hmac.compare_digest(request_id, preview_id(nonce))):
                    return _result("Use a request ID from this connection.")
                receipt = self.lookup(root, request_id)
            else:
                if name == COMPOSE:
                    verify_single_source(args)
                request_id = preview_id(secrets.token_hex(16))
                if isinstance(rpc_id, str):
                    minimum = _review_notice(request_id)
                    if len(_frame({"jsonrpc": "2.0", "id": rpc_id, **minimum})) > LINE_LIMIT:
                        return _error(-32603, "Insufficient response space for a review ID")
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
                data["review"] = REVIEW
            meta = params.get("_meta")
            if isinstance(meta, dict) and meta.get(ACTION_META) is True:
                data["next_actions"] = next_actions(data["status"])
            return _structured(data)
        except Exception as exc:
            from .api_errors import WorkbenchAPIError
            from .contracts.common.errors import OperationValidationError

            if isinstance(exc, WorkbenchAPIError):
                if exc.code == "OPERATION_DENIED":
                    return _result("Project permission required. Review the operation in Workbench.")
                if exc.status_code in (404, 409):
                    return _result("Record missing or changed. Reopen the selected dataset in Workbench.")
            if isinstance(exc, OperationValidationError) or (isinstance(exc, WorkbenchAPIError) and exc.status_code == 422):
                return _result("Check the selected dataset and bindings in Add step > Research.")
            return _result("Workbench could not verify this request. Check the local review before retrying.")

    def serve(self, reader, writer):
        protocol, call = Protocol(), self.connection()
        while raw := reader.readline(LINE_LIMIT + 1):
            action, request = protocol.receive(raw)
            if action == Protocol.IGNORE:
                continue
            if action == Protocol.REPLY:
                writer.write(request)
                writer.flush()
                if len(raw) > LINE_LIMIT:
                    return
                continue
            envelope = {"jsonrpc": "2.0", "id": request["id"]}
            if action == Protocol.LIST:
                result = {"result": {"tools": [{"name": key, **spec} for key, spec in self.tools.items()]}}
            elif action == Protocol.CALL:
                result = call(request.get("params", {}), request["id"])
            else:
                raise RuntimeError("Invalid server action")
            try:
                frame = _checked_frame(envelope | result)
            except ValueError:
                data = result.get("result", {}).get("structuredContent", {})
                fallback = (_review_notice(data["request_id"]) if "review" in data and "request_id" in data
                            else _error(-32603, "Response exceeds 1 MiB or is invalid"))
                frame = _checked_frame(envelope | fallback)
            writer.write(frame)
            writer.flush()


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
