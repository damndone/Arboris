"""Replay two terminal Ask bindings using the recorded arguments and original AME artifact."""
import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from jsonschema import Draft202012Validator

from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.model import OpenAICompatibleModelAdapter
from workbench.agent.orchestrator import WorkbenchOrchestrator
from workbench.agent.permission_config import project_permission_rules
from workbench.agent.session import EntryRef, JsonlSessionRepository
from workbench.egress import egress_project
from workbench.llm import client
from workbench.llm.config import LLMConfig


def wire(body):
    return httpx.Request("POST", "https://offline.invalid", json=body).content


def update_schema(tools):
    return next(t["function"]["parameters"] for t in tools if t["function"]["name"] == "update_plan")


def replay(position, root, ordinal):
    with (position / "provider_tape.jsonl").open() as tape:
        rows = [json.loads(line) for line in tape]
    row = rows[ordinal - 1]
    original = row["request"]
    assert len(wire(original)) == row["request_bytes"] and sha256(wire(original)).hexdigest() == row["request_sha256"]
    assert sha256(row["response_raw"].encode()).hexdigest() == row["response_sha256"]
    calls = [c for line in row["response_raw"].splitlines() if line.startswith("data: {")
             for choice in json.loads(line[6:])["choices"] for c in choice["delta"].get("tool_calls", [])]
    call, = calls
    assert call["function"]["name"] == "update_plan"
    args = json.loads(call["function"]["arguments"])
    submitted = args["completion_evidence"]
    item = submitted["bound_result"] if ordinal == 15 else submitted["results"][0]
    bound = {k: item[k] for k in ("run_id", "artifact_id")}
    corrected = {**args, "completion_evidence": {"results": [bound]}}
    assert update_schema(original["tools"])["properties"]["completion_evidence"] == {"type": "object"}
    assert Draft202012Validator(update_schema(original["tools"])).is_valid(args)

    subprocess.run(["/bin/cp", "-cR", str(position / "generation-1/project"), str(root)], check=True)
    repo = JsonlSessionRepository(root / "workbench")
    session_log, = (repo.root / "agent-sessions").glob("agent_chain*.jsonl")
    session = session_log.stem
    entries = repo.get_branch(session)
    actual, = [e for e in entries if e.payload.get("role") == "tool" and e.payload["tool_call_id"] == call["id"]]
    failure = json.loads(actual.payload["content"])
    assert failure["error"] == "invalid_tool_arguments"
    if ordinal == 15:
        before, = [e for e in entries if e.payload.get("name") == "workbench_completion_recovery"]
    else:
        prior = original["messages"][-1]
        before, = [e for e in entries if e.payload.get("role") == "tool" and e.payload["tool_call_id"] == prior["tool_call_id"]]
    if repo.get_metadata(session)["status"] == "running":
        repo.update_status(session, "idle")
    repo.rewind(session, EntryRef(session, before.entry_id))
    chain = repo.get_metadata(session)["chain_id"]
    orch = WorkbenchOrchestrator(repo, AgentEventStream(repo.root), main_session_id="agent_main",
                                 context_provider=NodeOperationContextProvider(root))
    orch.execution_mode = "ask"
    orch.execution_policy = "proposal_only"
    orch.permission_rules = project_permission_rules(root)
    count = len(orch.operation_store.list_records())
    bodies = []
    def respond(request):
        body = json.loads(request.content)
        if not bodies:
            schema = update_schema(body["tools"])
            assert not Draft202012Validator(schema).is_valid(args)
            assert Draft202012Validator(schema).is_valid(corrected)
            delta = {"tool_calls": [{"index": 0, "id": "structure-only", "function": {
                "name": "update_plan", "arguments": json.dumps(corrected)}}]}
            finish = "tool_calls"
        else:
            delta, finish = {"content": "Recorded."}, "stop"
        bodies.append(body)
        chunk = {"choices": [{"delta": delta, "finish_reason": finish}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n")
    config = LLMConfig("https://integrate.api.nvidia.com/v1", "offline", original["model"], provider_id="nvidia")
    core = AgentCore(repo, orch.events, OpenAICompatibleModelAdapter(config), session_id=session)
    orch.register_chain(chain, session, core)
    with egress_project(root), patch.object(client, "_async_client_factory",
            lambda cfg: httpx.AsyncClient(transport=httpx.MockTransport(respond))):
        asyncio.run(core.continue_(budget={"max_steps": 2, "timeout_s": 300}))
    receipt, = [json.loads(e.payload["content"]) for e in repo.get_branch(session)
                if e.payload.get("role") == "tool" and e.payload.get("tool_call_id") == "structure-only"]
    inspected = asyncio.run(orch.tool_registry(chain).execute({"tool_id": "inspect_analysis_completion",
        "tool_call_id": "verify", "arguments": {}}, session_id=session))
    assert receipt["ok"] and receipt["output"]["saved"] is True
    assert inspected.ok and inspected.output["status"] == "partial"
    assert inspected.output["missing"] == ["question:requested_probability_change"]
    assert len(orch.operation_store.list_records()) == count
    baseline = update_schema(original["tools"])
    candidate = update_schema(bodies[0]["tools"])
    assert {**candidate, "properties": {**candidate["properties"],
            "completion_evidence": baseline["properties"]["completion_evidence"]}} == baseline
    return {"request": ordinal, "historical_error_details": failure["error_details"],
            "historical_request_sha256": row["request_sha256"], "old_wire_schema_accepted_original": True,
            "candidate_wire_schema_rejects_original": True, "candidate_wire_schema_accepts_shape_only": True,
            "tool_schema_delta_bytes": len(wire(candidate)) - len(wire(baseline)), "original_reference": bound,
            "saved": receipt["output"]["saved"], "save_error": receipt["output"].get("error"),
            "status": inspected.output["status"], "missing": inspected.output["missing"],
            "new_operation_records": 0, "new_remote_requests": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("position", type=Path)
    args = parser.parse_args()
    for ordinal in (15, 16):
        with TemporaryDirectory() as temp:
            print(json.dumps(replay(args.position, Path(temp) / "project", ordinal), ensure_ascii=False))
