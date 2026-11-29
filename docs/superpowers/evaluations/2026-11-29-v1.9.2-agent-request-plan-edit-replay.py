"""Replay the two real Ask checkpoints around a draft edit, offline to a mock HTTP provider."""
import argparse
import asyncio
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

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


def compare(position, root, ordinal, *, control=None):
    with (position / "provider_tape.jsonl").open() as stream:
        rows = [json.loads(line) for line in islice(stream, 7)]
    for row in rows[4:7]:
        wire = httpx.Request("POST", "https://offline.invalid", json=row["request"]).content
        assert len(wire) == row["request_bytes"] and sha256(wire).hexdigest() == row["request_sha256"]
        assert sha256(row["response_raw"].encode()).hexdigest() == row["response_sha256"]
    original = rows[ordinal - 1]["request"]
    lookup_id = rows[4]["request"]["messages"][-1]["tool_call_id"]
    def contract(body):
        return json.loads(next(m["content"] for m in body["messages"] if m.get("tool_call_id") == lookup_id))
    old = contract(original)
    assert ("proposal_fields" in old["output"]) == (ordinal == 5)
    attempt, = rows[6]["request"]["messages"][-2]["tool_calls"]
    assert attempt["function"]["name"] == "run_operation"
    args = json.loads(attempt["function"]["arguments"])
    assert "plan_step_id" in args and "run_id" not in args["target"]
    rejection = json.loads(rows[6]["request"]["messages"][-1]["content"])
    assert not rejection["ok"] and rejection["error"] == "invalid_tool_arguments"
    subprocess.run(["/bin/cp", "-cR", str(position / "generation-1/project"), str(root)], check=True)
    repo = JsonlSessionRepository(root / "workbench")
    session_log, = (repo.root / "agent-sessions").glob("agent_chain*.jsonl")
    session = session_log.stem
    last_id = original["messages"][-1]["tool_call_id"]
    entry, = [e for e in repo.get_branch(session) if e.payload.get("role") == "tool" and
              e.payload["tool_call_id"] == last_id]
    # This temporary clone has no active worker. An in-flight recording can
    # still have a running lifecycle marker at the time the clone was taken.
    if repo.get_metadata(session)["status"] == "running":
        repo.update_status(session, "idle")
    repo.rewind(session, EntryRef(session, entry.entry_id))
    chain = repo.get_metadata(session)["chain_id"]
    ops = WorkbenchOrchestrator(repo, AgentEventStream(repo.root), main_session_id="agent_main",
                                context_provider=NodeOperationContextProvider(root))
    ops.execution_mode = "ask"
    ops.execution_policy = "proposal_only"
    ops.permission_rules = project_permission_rules(root)
    count = len(ops.operation_store.list_records())
    packets = []
    def respond(request):
        body = json.loads(request.content)
        packets.append(body)
        if len(packets) == 1:
            receipt = contract(body)
            assert receipt["result_ref"].partition(".")[0] == old["result_ref"].partition(".")[0]
            assert {k: v for k, v in receipt["output"].items() if k != "proposal_fields"} == {
                k: v for k, v in old["output"].items() if k != "proposal_fields"}
            fields = receipt["output"]["proposal_fields"]
            assert fields["operation_id"] == args["operation_id"]
            assert fields["omit_from_full_proposal"] == ["plan_step_id"]
            args.pop("plan_step_id")
            args.update(fields["inspected_address"])
            if control == "stale_head":
                args["preconditions"] = {**args["preconditions"], "active_head_run_id": "obsolete-head"}
            elif control == "wrong_node":
                args["target"] = {**args["target"], "node_ref": "stage:cleaned"}
            delta = {"tool_calls": [{"index": 0, "id": "verified-address", "function": {
                "name": "run_operation", "arguments": json.dumps(args)}}]}
            finish = "tool_calls"
        else:
            delta, finish = {"content": "Recorded."}, "stop"
        chunk = {"choices": [{"delta": delta, "finish_reason": finish}],
                 "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n")
    config = LLMConfig("https://integrate.api.nvidia.com/v1", "offline", original["model"], provider_id="nvidia")
    core = AgentCore(repo, ops.events, OpenAICompatibleModelAdapter(config), session_id=session)
    ops.register_chain(chain, session, core)
    with egress_project(root), patch.object(client, "_async_client_factory",
            lambda config: httpx.AsyncClient(transport=httpx.MockTransport(respond))):
        asyncio.run(core.continue_(budget={"max_steps": 3, "timeout_s": 300}))
    outcome, = [json.loads(e.payload["content"]) for e in repo.get_branch(session) if e.payload.get("role") == "tool"
                and e.payload.get("tool_call_id") == "verified-address"]
    if control:
        assert not outcome["ok"]
    else:
        assert outcome["ok"] and outcome["output"]["requires_confirmation"]
        assert outcome["output"]["proposal"]["operation_id"] == "model.rerun"
    assert len(ops.operation_store.list_records()) == count
    new = contract(packets[0])
    return {"request": ordinal, "original_sha256": rows[ordinal - 1]["request_sha256"],
            "historical_receipt_bytes": len(next(m["content"] for m in original["messages"] if m.get("tool_call_id") == lookup_id).encode()),
            "candidate_receipt_bytes": len(next(m["content"] for m in packets[0]["messages"] if m.get("tool_call_id") == lookup_id).encode()),
            "address": new["output"]["proposal_fields"]["inspected_address"], "control": control,
            "requires_confirmation": (outcome["output"] or {}).get("requires_confirmation", False),
            "tool_error": outcome.get("error"), "tool_error_details": outcome.get("error_details"), "new_operation_records": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("position", type=Path)
    args = parser.parse_args()
    for ordinal, control in [(5, None), (6, None), (6, "stale_head"), (6, "wrong_node")]:
        with TemporaryDirectory() as temp:
            print(json.dumps(compare(args.position, Path(temp) / "project", ordinal, control=control), ensure_ascii=False))
