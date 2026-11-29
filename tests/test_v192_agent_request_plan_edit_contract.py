"""One saved draft edit may separate a targeted inspection from the full proposal."""
import json

import pytest

from tests.test_v192_agent_request_projection import append_result, setup
from workbench.agent.context import ContextBuilder
from workbench.agent.model import ModelRequest, provider_request_parts
from workbench.agent.request_details import request_messages
from workbench.egress import egress_project, guard_outgoing_messages


def project(repo, tools, root):
    snapshot = ContextBuilder(repo).build("chain")
    messages = request_messages(snapshot, repo, "chain", {t["tool_id"] for t in tools}, set())
    wire, _ = provider_request_parts(ModelRequest(messages=messages, tools=tools), reasoning_source=None)
    with egress_project(root):
        guarded = guard_outgoing_messages(wire, base_url="https://offline.invalid")
    return json.loads(next(m["content"] for m in guarded if m.get("tool_call_id") == "contract"))["output"]


@pytest.mark.parametrize(("operation", "saved", "intervening", "expected"), [
    ("model.rerun", True, None, True), ("operation.multi_step", True, None, False),
    ("model.rerun", False, None, False), ("model.rerun", True, "inspect_data_schema", False),
])
def test_proposal_address_after_one_plan_edit(tmp_path, monkeypatch, operation, saved, intervening, expected):
    repo, reg, _ = setup(tmp_path, monkeypatch)
    output = {"operation": {"operation_id": "model.rerun", "operation_version": "v1"},
              "node": {"kind": "model", "id": "model:seed"}, "owner_run_id": "owner", "op_node_id": "model:seed",
              "active_head_run_id": "head", "context_version": "node-operation-context/v1",
              "context_fingerprint": "nocv1:12345678", "owner_resolution": "active_head_contains_node",
              "contract": {"op_type": "ols", "schema_id": "ols@v1", "notes": "x" * 2000}}
    append_result(repo, "chain", "inspect_operation_contract", "contract", output)
    desc = reg.descriptors()
    initial = project(repo, desc, tmp_path)
    if intervening:
        append_result(repo, "chain", intervening, "other", {})
    append_result(repo, "chain", "update_plan", "edit", {
        "saved": saved, "plan": {"status": "draft", "steps": [{"status": "pending", "operation_ids": [operation]}]}})
    after = project(repo, desc, tmp_path)
    assert ("proposal_fields" in after) is expected
    if expected:
        assert after["proposal_fields"] == initial["proposal_fields"]
        assert after["proposal_fields"]["inspected_address"] == {
            "target": {"run_id": "owner", "node_ref": "model:seed"},
            "preconditions": {"active_head_run_id": "head"}}
        assert after["proposal_fields"]["omit_from_full_proposal"] == ["plan_step_id"]
        assert "proposal_fields" not in project(repo, [t for t in desc if t["tool_id"] != "run_operation"], tmp_path)
        repo.append("chain", "message", {"role": "user", "content": "Use a different target."})
        assert "proposal_fields" not in project(repo, desc, tmp_path)
