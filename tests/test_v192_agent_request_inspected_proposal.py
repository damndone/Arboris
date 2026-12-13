"""Show the callable proposal's target fields with its inspected contract."""
import json

import pytest
from jsonschema import Draft202012Validator

from tests.test_v192_agent_request_projection import append_result, offered, setup
from workbench.agent.context import ContextBuilder
from workbench.agent.model import ModelRequest, provider_request_parts
from workbench.agent.request_details import request_messages
from workbench.egress import egress_project, guard_outgoing_messages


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


def _parameters(tools):
    return next(tool["function"]["parameters"] for tool in tools if tool["function"]["name"] == "update_plan")


@pytest.mark.parametrize("question", ["工资和工时的处理效应各是多少？", "Compare the requested outcomes."])
def test_first_provider_request_exposes_a_fillable_source_and_all_plan_targets(tmp_path, monkeypatch, question):
    _, registry, ask = setup(tmp_path, monkeypatch)
    tools = ask(question)["tools"]
    plan = _parameters(tools)
    completion = plan["properties"]["completion"]
    fields = completion["properties"]
    assert {"scope", "source", "playbooks", "target", "targets"} <= fields.keys()
    assert {"run_id", "artifact_id"} <= fields["source"]["properties"].keys()
    assert {"estimand", "outcome", "treatment"} <= fields["target"]["properties"].keys()
    target = {"estimand": "ATT", "outcome": "hours", "treatment": "enrolled"}
    source = {"run_id": "r", "artifact_id": "d"}
    common = {"scope": "question", "playbooks": [], "source": source}
    validator = Draft202012Validator(plan)
    assert validator.is_valid({"completion": {**common, "target": target}})
    assert validator.is_valid({"completion": {**common, "targets": [target, {**target, "outcome": "income"}]}})
    assert not validator.is_valid({"completion": {**common, "targets": [target, {"outcome": "income"}]}})
    assert not validator.is_valid({"completion": {**common, "target": target, "targets": [target, target]}})
    assert not validator.is_valid({"completion": {**common, "targets": [{**target, "outcome": str(i)} for i in range(7)]}})
    registered = next(tool["input_schema"] for tool in registry.descriptors() if tool["tool_id"] == "update_plan")
    assert plan == registered
    full = Draft202012Validator(registered)
    for replacement, valid in [
        ({"scope": "analysis", "playbooks": []}, False),
        ({"scope": "question", "playbooks": ["ols"]}, False),
        ({"scope": "analysis", "playbooks": ["ols"]}, True),
        ({"unexpected": 1}, False),
        ({"source": {**source, "unexpected": 1}}, False),
    ]:
        request = {"completion": {**common, **replacement}}
        assert full.is_valid(request) is valid
        assert validator.is_valid(request) is valid
    for playbooks, valid in [([], False), (["ols"], True)]:
        request = {"completion": {"source": source, "playbooks": playbooks}}
        assert full.is_valid(request) is valid
        assert validator.is_valid(request) is valid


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


def test_compact_read_preserves_the_repeat_notice_on_the_provider_wire(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    name = "inspect_operation_contract"
    guidance = "This inspection was already answered. Use its existing evidence."
    output = {"operation": {"operation_id": "model.rerun"}, "contract": {"notes": "a" * 3000}}
    for call_id in ("first", "repeat"):
        repo.append("chain", "message", {"role": "assistant", "content": "", "tool_calls": [
            {"tool_id": name, "tool_call_id": call_id, "arguments": {"operation_id": "model.rerun"}}]})
        receipt = {"ok": True, "error": None, "output": output}
        if call_id == "repeat":
            receipt.update(already_answered_this_turn=True, guidance=guidance)
        repo.append("chain", "message", {"role": "tool", "tool_call_id": call_id, "name": name,
                                         "content": json.dumps(receipt)})

    messages = ask("Summarize the evidence already found.")["messages"]
    sent = {m["tool_call_id"]: json.loads(m["content"]) for m in messages if m.get("role") == "tool"}
    assert "already_answered_this_turn" not in sent["first"]
    assert sent["repeat"]["already_answered_this_turn"] is True
    assert sent["repeat"]["guidance"] == guidance
    assert sent["repeat"]["result_ref"]
    assert "notes" not in sent["repeat"]["output"].get("contract", {})


def test_first_http_request_names_the_audience_and_possible_display_receipt(tmp_path, monkeypatch):
    _, registry, ask = setup(tmp_path, monkeypatch)
    brief = offered(ask("Estimate the requested effect."))["show_dataset_rows"]["description"]
    first = brief.partition(". ")[0]
    assert len(first) < 150
    assert "User row table" in first and "receipt if private" in first
    full = next(t["description"] for t in registry.descriptors() if t["tool_id"] == "show_dataset_rows")
    assert "stage:raw, stage:cleaned" in full and "derived dataset" in full
    assert "when the user asks to see records" in full and "only a summary" in full
