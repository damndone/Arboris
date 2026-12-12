"""Independent source and method inspections can share one model round trip."""
import json

import pandas as pd

from tests.test_v192_agent_column_variation import source
from tests.test_v192_agent_request_projection import setup


def test_paired_inspections_publish_both_results_in_call_order(tmp_path, monkeypatch):
    frame = pd.DataFrame({"level": [2, 4, 3], "value": [1, 0, 1]})
    root, run, _ = source(tmp_path, frame)
    address = {"run_id": run, "node_id": "stage:source", "active_head_run_id": run}
    contract = dict(address, operation_id="operation.multi_step", step_operation_ids=["test.evidence"])
    reads = [("inspect_data_schema", address), ("inspect_operation_contract", contract)]
    observed = []

    def respond(bodies):
        observed.append(bodies[-1])
        if len(bodies) == 1:
            return {"tool_calls": [{"index": i, "id": name, "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)}}
                    for i, (name, arguments) in enumerate(reads)]}, "tool_calls"
        return {"content": "Read both declarations."}, "stop"

    repo, _, ask = setup(root, monkeypatch, respond=respond)
    body = ask("Inspect the columns and the test contract.")
    assert len(observed) == 2
    messages = [m for m in body["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in messages] == [name for name, _ in reads]
    schema, operation = [json.loads(m["content"])["output"] for m in messages]
    assert schema["data_schema"]["row_count"] == len(frame)
    assert schema["inspected_address"] == operation["inspected_address"]
    assert "test.evidence" in operation["contract"]["step_vocabulary"]["step_operations"]
    saved = [e.payload for e in repo.get_branch("chain") if e.entry_type == "message" and e.payload.get("role") == "tool"]
    assert [m["name"] for m in saved] == [name for name, _ in reads]
    original = json.loads(saved[-1]["content"])["output"]["contract"]
    assert "items" in original["editable_schema"]["properties"]["steps"]


def test_registry_classifies_each_call_once_and_keeps_unknown_barriers(monkeypatch):
    from workbench.agent.tools import ToolRegistry

    tools = ToolRegistry()
    seen = []
    monkeypatch.setattr(tools, "is_read_only", lambda name: seen.append(name) or name == "read")
    calls = [{"tool_id": name} for name in ["read", "read", "unknown", "read", "write", "read", "read"]]
    assert list(map(len, tools.read_batches(calls))) == [2, 1, 1, 1, 2]
    assert seen == [call["tool_id"] for call in calls]
