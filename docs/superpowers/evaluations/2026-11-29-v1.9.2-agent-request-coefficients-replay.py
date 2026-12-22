"""Rebuild the fifth recorded Ask HTTP request from its original coefficient receipt."""
import argparse
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from workbench.agent.request_details import result_reference
from workbench.egress import REQUEST_RESULT_REF, egress_project, policy_path
from workbench.llm.client import _chat_request_payload
from workbench.llm.config import LLMConfig


def wire(body):
    # Exercise httpx's normal JSON serialization and transport boundary offline.
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=req.content))) as client:
        return client.post("https://offline.invalid/v1/chat/completions", json=body).content


def compare(position):
    with (position / "provider_tape.jsonl").open() as tape:
        rows = [json.loads(line) for line in islice(tape, 5)]
    for row in rows:
        raw = wire(row["request"])
        assert sha256(raw).hexdigest() == row["request_sha256"] and len(raw) == row["request_bytes"]
        assert sha256(row["response_raw"].encode()).hexdigest() == row["response_sha256"]
    original = rows[-1]["request"]
    receipt = original["messages"][-1]
    compact = json.loads(receipt["content"])
    tool = "inspect_project_model_coefficients"
    project = position.resolve() / "generation-1/project"
    files = (project / "workbench/agent-sessions").glob("agent_chain*.jsonl")
    entries = [json.loads(line) for file in files for line in file.read_text().splitlines()]
    entry, = [e for e in entries if e["entry_id"] == compact["result_ref"].partition(".")[0]]
    payload = entry["payload"]
    assert payload["name"] == tool and receipt["tool_call_id"] == payload["tool_call_id"]
    assert result_reference(str(project / "workbench"), entry["session_id"], entry["entry_id"],
                            tool, payload["content"]) == compact["result_ref"]
    note, = [e["payload"] for e in entries if e["payload"].get("name") == "workbench_data_prefetch"]
    messages = [{**m, "content": note["content"]} if m.get("name") == note["name"] else m
                for m in original["messages"]]
    messages[-1] = {**receipt, "content": payload["content"], REQUEST_RESULT_REF: compact["result_ref"]}
    config = LLMConfig("https://integrate.api.nvidia.com/v1", "offline", original["model"],
                       provider_id="nvidia", reasoning_efforts=("high",))
    controls = {k: original[k] for k in ("tool_choice", "thinking", "max_tokens", "reasoning_effort") if k in original}
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        if policy_path(project).is_file():
            policy_path(root).parent.mkdir(parents=True)
            policy_path(root).write_bytes(policy_path(project).read_bytes())
        with egress_project(root):
            candidate = _chat_request_payload(messages, config, original["tools"], model_config=controls, stream=True)
    encoded = wire(candidate)
    result = json.loads(candidate["messages"][-1]["content"])
    assert result["result_ref"] == compact["result_ref"]
    registered = json.loads(payload["content"])["output"]["models"][0]
    projected = result["output"]["models"][0]
    assert projected["coefficients"] == registered["coefficients"] and projected["evidence_ref"] == registered["evidence_ref"]
    assert {**candidate, "messages": [*candidate["messages"][:-1], receipt]} == original
    return {"recorded_first_four_tools": [
               [c["function"]["name"] for c in row["request"]["messages"][-2]["tool_calls"]] for row in rows[1:]],
            "recorded_request_bytes": rows[-1]["request_bytes"], "candidate_request_bytes": len(encoded),
            "old_receipt_bytes": len(receipt["content"].encode()),
            "new_receipt_bytes": len(candidate["messages"][-1]["content"].encode()),
            "registered_receipt_bytes": len(payload["content"].encode()),
            "projected_model_bytes": len(json.dumps([projected], ensure_ascii=False, separators=(",", ":")).encode()),
            "coefficient": projected["coefficients"], "request_sha256": sha256(encoded).hexdigest(),
            "source_request_sha256": rows[-1]["request_sha256"], "new_provider_calls": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("position", type=Path)
    print(json.dumps(compare(parser.parse_args().position), indent=2))
