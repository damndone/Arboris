"""Show the callable proposal's target fields with its inspected contract."""
import json

import pytest

from tests.test_v192_agent_request_projection import append_result, offered, setup


@pytest.mark.parametrize("notes_size", [0, 2000])
@pytest.mark.parametrize(("operation", "preconditions"), [
    ("model.rerun", {"active_head_run_id"}),
    ("operation.multi_step", {"active_head_run_id", "context_version", "context_fingerprint", "owner_resolution"}),
])
def test_guarded_contract_keeps_registered_proposal_address_fields(tmp_path, monkeypatch, operation, preconditions, notes_size):
    repo, registry, ask = setup(tmp_path, monkeypatch)
    operation_schema = next(t for t in registry.descriptors() if t["tool_id"] == "run_operation")["input_schema"]
    branch = next(b["properties"] for b in operation_schema["oneOf"]
                  if b["properties"].get("operation_id", {}).get("const") == operation)
    append_result(repo, "chain", "inspect_operation_contract", "inspected", {
        "operation": {"operation_id": operation, "operation_version": "v1"},
        "context_version": "node-operation-context/v1", "context_fingerprint": "known-fp",
        "owner_resolution": "active_head_contains_node", "active_head_run_id": "head",
        "op_node_id": "model:ols_1", "owner_run_id": "head",
        "contract": {"op_type": "ols", "schema_id": "ols@v1", "editable_schema": {"notes": "x" * notes_size}},
    })
    packet = ask("Propose the inspected operation.", answered=False)
    receipt = json.loads(next(m["content"] for m in packet["messages"] if m.get("tool_call_id") == "inspected"))
    fields = receipt["output"]["proposal_fields"]
    assert fields["operation_id"] == operation
    for name in ("target", "preconditions"):
        assert set(fields[name]["required"]) == set(branch[name]["required"])
        assert set(fields[name]["optional"]) == set(branch[name]["properties"]) - set(branch[name]["required"])
    assert set(fields["preconditions"]["required"]) == preconditions
    assert "node_ref" in fields["target"]["required"] and "model_id" not in fields["target"]["optional"]
    assert "result_ref" not in receipt and receipt["output"]["contract"]["editable_schema"]["notes"] == "x" * notes_size
    assert offered(packet)["run_operation"]["parameters"]["properties"]["target"] == {"type": "object"}

    next_packet = ask("Now review the completed action.")
    previous = json.loads(next(m["content"] for m in next_packet["messages"] if m.get("tool_call_id") == "inspected"))
    assert "proposal_fields" not in previous["output"]
    assert ("result_ref" in previous) is bool(notes_size)
    assert next_packet["tools"] == packet["tools"]
    original = next(e for e in repo.get_branch("chain") if e.payload.get("tool_call_id") == "inspected")
    assert "proposal_fields" not in original.payload["content"]


def test_unoffered_inspection_does_not_publish_a_proposal_shape(tmp_path, monkeypatch):
    from workbench.agent.context import ContextBuilder
    from workbench.agent.model import ModelRequest, provider_request_parts
    from workbench.agent.request_details import request_messages
    from workbench.egress import guard_outgoing_messages

    repo, registry, _ = setup(tmp_path, monkeypatch)
    append_result(repo, "chain", "inspect_operation_contract", "not-offered", {
        "operation": {"operation_id": "model.rerun", "operation_version": "v1"},
        "contract": {"op_type": "ols", "schema_id": "ols@v1", "editable_schema": {"notes": "x" * 2000}},
    })
    offered_tools = [t for t in registry.descriptors() if t["tool_id"] != "run_operation"]
    messages = request_messages(ContextBuilder(repo).build("chain"), repo, "chain",
                                {t["tool_id"] for t in offered_tools}, set())
    wire, _ = provider_request_parts(ModelRequest(messages=messages, tools=offered_tools), reasoning_source=None)
    visible = guard_outgoing_messages(wire, base_url="https://offline.invalid")
    receipt = json.loads(next(m["content"] for m in visible if m.get("tool_call_id") == "not-offered"))
    assert "proposal_fields" not in receipt["output"]
