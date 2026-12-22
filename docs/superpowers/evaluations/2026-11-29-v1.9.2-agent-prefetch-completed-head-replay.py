"""Replay a missing-head discovery and its recorded retry against the original APFS seed."""
import argparse
import asyncio
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import httpx

from workbench.agent.chains import ChainStore
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolRegistry


def exchange(row):
    messages = row["request"]["messages"]
    receipt = messages[-1]
    call, = [call for message in messages if message["role"] == "assistant"
             for call in message.get("tool_calls", []) if call["id"] == receipt["tool_call_id"]]
    assert call["function"]["name"] == "inspect_completed_operations"
    return {"tool_call_id": call["id"], "tool_id": call["function"]["name"],
            "arguments": json.loads(call["function"]["arguments"])}, json.loads(receipt["content"])


def replay(position, project):
    with (position / "provider_tape.jsonl").open() as stream:
        rows = [json.loads(line) for line in islice(stream, 3)]
    for row in rows:
        wire = httpx.Request("POST", "https://offline.invalid", json=row["request"]).content
        assert len(wire) == row["request_bytes"] and sha256(wire).hexdigest() == row["request_sha256"]
    first, failure = exchange(rows[1])
    retry, answer = exchange(rows[2])
    seed = json.loads((position / "seed/seed.json").read_bytes())
    head = seed["run_id"]
    assert first["arguments"]["owner_run_id"] == head
    assert retry["arguments"] == {**first["arguments"], "active_head_run_id": head}
    assert failure["error"] == "invalid_tool_arguments" and answer["ok"]
    assert Path(seed["directory"]).name == seed["directory"]
    subprocess.run(["/bin/cp", "-cR", str(position / "seed" / seed["directory"] / "project"), str(project)],
                   check=True)
    source = position / "generation-1/project/workbench"
    chain, = [c for c in ChainStore(source, create=False).list_records()
              if c.get("parent_chain_id") is None and c["source_run_id"] == c["active_head_run_id"] == head]
    session, chain_id = chain["agent_session_id"], chain["chain_id"]
    binding = JsonlSessionRepository(source, create=False).get_metadata(session)
    assert binding["role"] == "chain" and binding["chain_id"] == chain_id
    root = project / "workbench"
    JsonlSessionRepository(root).create_session(session, role="chain", chain_id=chain_id)
    ChainStore(root).create_root(chain_id=chain_id, run_family_id=chain["run_family_id"],
                                 active_head_run_id=head, agent_session_id=session)
    registry = ToolRegistry()
    for tool in NodeOperationContextProvider(project).tool_definitions(chain_id=chain_id, session_id=session):
        registry.register(tool)
    inferred = asyncio.run(registry.execute(first, session_id=session))
    explicit = asyncio.run(registry.execute(retry, session_id=session))
    assert inferred.ok and explicit.ok
    observed = dict(inferred.output)
    notes = observed.pop("workbench_notes")
    assert observed == explicit.output == answer["output"]
    return {"verified_request_sha256": [r["request_sha256"] for r in rows], "recorded_error": failure["error"],
            "new_first_matches_recorded_retry": True, "notes": notes, "completed_operations": observed["completed_operations"],
            "context_fingerprint": observed["context_fingerprint"], "new_provider_requests": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("position", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        print(json.dumps(replay(args.position, Path(temp) / "project"), ensure_ascii=False, indent=2))
