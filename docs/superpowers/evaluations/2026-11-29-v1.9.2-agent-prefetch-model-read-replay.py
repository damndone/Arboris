"""Compare the two recorded node-as-record calls with the scoped public model reader."""
import argparse
import asyncio
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
import runpy
import subprocess
from tempfile import TemporaryDirectory

import httpx

from workbench.agent.initial_plan_facts import prefetch_message
from workbench.agent.tools import ToolRegistry
from workbench.egress import egress_project
from workbench.llm.client import _chat_request_payload
from workbench.llm.config import LLMConfig


def replay(position, project):
    with (position / "provider_tape.jsonl").open() as tape:
        rows = [json.loads(line) for line in islice(tape, 3)]
    for row in rows:
        raw = httpx.Request("POST", "https://offline.invalid", json=row["request"]).content
        assert len(raw) == row["request_bytes"] and sha256(raw).hexdigest() == row["request_sha256"]
        assert sha256(row["response_raw"].encode()).hexdigest() == row["response_sha256"]

    original = rows[0]["request"]
    archived = rows[2]["request"]["messages"]
    failed = json.loads(archived[-1]["content"])
    call, = archived[-2]["tool_calls"]
    args = json.loads(call["function"]["arguments"])
    assert call["function"]["name"] == "inspect_operation_artifact"
    assert call["id"] == archived[-1]["tool_call_id"]
    assert args["operation_record_id"] == args["op_node_id"] and args["artifact_id"] == "model_summary"
    source = position / "generation-1/project"
    subprocess.run(["/bin/cp", "-cR", str(source), str(project)], check=True)
    session_log, = (project / "workbench/agent-sessions").glob("agent_chain*.jsonl")
    entries = [json.loads(line) for line in session_log.read_text().splitlines()]
    record = {"seed_run_id": json.loads((position / "seed/seed.json").read_bytes())["run_id"],
              "conversation": {"session_id": session_log.stem, "entries": entries}}
    opening_scope = runpy.run_path(str(Path(__file__).with_name(
        "2026-11-20-v1.9.2-agent-prefetch-replay.py")))["opening_scope"]
    _, scope, session, chain, opening = opening_scope(record, project)
    config = LLMConfig("https://integrate.api.nvidia.com/v1", "offline", original["model"],
                       provider_id="nvidia", reasoning_efforts=("high",))
    content = prefetch_message(scope, chain, session, opening["payload"]["content"], config=config)
    note = "workbench_data_prefetch"
    messages = [{**m, "content": content} if m.get("name") == note else m for m in original["messages"]]
    controls = {k: original[k] for k in ("tool_choice", "thinking", "reasoning_effort", "max_tokens") if k in original}
    with egress_project(project):
        candidate = _chat_request_payload(messages, config, original["tools"], model_config=controls, stream=True)
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=req.content))) as http:
        wire = http.post("https://offline.invalid/v1/chat/completions", json=candidate).content
    wire_messages = json.loads(wire)["messages"]
    idx, = [i for i, m in enumerate(wire_messages) if m.get("name") == note]
    previous = json.loads(original["messages"][idx]["content"])
    projected = json.loads(wire_messages[idx]["content"])
    facts = projected["context"]["observations"]
    read = facts.pop("seed_summary_read")
    assert facts == previous["context"]["observations"]
    assert projected["guidance"].startswith(previous["guidance"])
    wire_messages[idx] = original["messages"][idx]
    assert {**candidate, "messages": wire_messages} == original

    registry = ToolRegistry()
    for tool in scope.context_provider.tool_definitions(chain_id=chain, session_id=session):
        registry.register(tool)
    def execute(tool, arguments):
        return asyncio.run(registry.execute({"tool_call_id": call["id"], "tool_id": tool, "arguments": arguments},
                                            session_id=session))
    refusal = execute(call["function"]["name"], args)
    assert not refusal.ok and refusal.error_details == failed["error_details"] and refusal.output is None
    assert read["arguments"] == {key: args[key] for key in ("op_node_id", "owner_run_id", "active_head_run_id")}
    assert json.loads(rows[1]["request"]["messages"][-1]["content"])["ok"]
    reply = execute(read["tool_id"], read["arguments"])
    assert reply.ok and reply.output["node"]["id"] == args["op_node_id"]
    return {"position": position.parents[1].name, "recorded_first_tool": rows[1]["request"]["messages"][-2][
                "tool_calls"][0]["function"]["name"], "recorded_second_call": args, "preserved_error": refusal.error_details,
            "verified_requests": [r["request_sha256"] for r in rows], "summary_read": read,
            "registered_model": reply.output["result_summary"]["model_identity"],
            "old_wire_bytes": rows[0]["request_bytes"], "new_wire_bytes": len(wire), "new_wire_sha256": sha256(wire).hexdigest(),
            "new_remote_requests": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("position", type=Path, nargs="+")
    for position in parser.parse_args().position:
        with TemporaryDirectory() as directory:
            print(json.dumps(replay(position, Path(directory) / "project"), ensure_ascii=False))
