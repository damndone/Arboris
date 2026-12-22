"""The same HTTP request carries one exact workflow declaration and the full inspected evidence."""
import asyncio
from copy import deepcopy
import hashlib
import json

import pytest

from tests.test_agent_context_tools import _write_project_run
from tests.test_v192_agent_request_projection import offered, request_details, setup
from workbench.egress import EgressPolicy, REQUEST_RESULT_REF, save_policy


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _inspect(project, monkeypatch, requested):
    _write_project_run(project)
    repo, registry, ask = setup(project, monkeypatch)
    args = {"owner_run_id": "run-a", "op_node_id": "model:ols_1", "active_head_run_id": "run-a",
            "operation_id": "operation.multi_step", "operation_version": "v1", "step_operation_ids": requested}
    call = {"tool_call_id": "lookup", "tool_id": "inspect_operation_contract", "arguments": args}
    result = asyncio.run(registry.execute(call, session_id="chain"))
    assert result.ok, result
    repo.append("chain", "message", {"role": "assistant", "content": "", "tool_calls": [call]})
    return repo, registry, ask, json.loads(_canonical(result.output))


def _append(repo, output):
    return repo.append("chain", "message", {"role": "tool", "tool_call_id": "lookup",
        "name": "inspect_operation_contract", "content": json.dumps({"ok": True, "error": None, "output": output})})


def _receipt(body):
    return json.loads(next(m["content"] for m in body["messages"] if m.get("tool_call_id") == "lookup"))


@pytest.mark.parametrize("requested", [[], ["model.genesis", "iv.first_stage"]])
def test_same_request_reconstructs_the_original_contract_including_all_source_exclusions(tmp_path, monkeypatch, requested):
    repo, _, ask, original = _inspect(tmp_path, monkeypatch, requested)
    entry = _append(repo, original)
    body = ask("Prepare the inspected steps.", answered=False)
    receipt = _receipt(body)
    assert "result_ref" not in receipt
    actual = receipt["output"]
    assert actual["proposal_fields"]["operation_id"] == original["operation"]["operation_id"]
    assert {**original, "contract": actual["contract"], "proposal_fields": actual["proposal_fields"]} == actual
    assert json.loads(entry.payload["content"])["output"] == original
    _check_contract(body, actual["contract"], original["contract"])


def as_published(original, allowed):
    """The registered contract as the model reads it outside progressive disclosure: each model family is a step
    compiled to model.genesis."""
    from workbench.agent.toolsets import with_family_steps
    from workbench.research_orchestration import family_steps

    expected = deepcopy(original)
    if not set(family_steps()) <= set(allowed):
        return expected
    properties = expected["editable_schema"]["properties"]
    properties["steps"] = with_family_steps(properties["steps"])
    source = expected["step_vocabulary"]["source"]
    assert "model.genesis" in source["declarable_by"], "A family step declares a source like model.genesis"
    source["declarable_by"] = [op for op in allowed if op in {*source["declarable_by"], *family_steps()}]
    return expected


def _check_contract(body, published, original):
    contract = deepcopy(published)
    branches = offered(body)["run_operation"]["parameters"]["oneOf"]
    fields, = [b["properties"] for b in branches
               if b["properties"].get("operation_id", {}).get("const") == contract["op_type"]]
    steps = fields["changes"]["properties"]["steps"]
    props = contract["editable_schema"]["properties"]
    assert props["steps"] == {"published_in": "run_operation.operation.multi_step.changes.steps",
                              "schema_sha256": hashlib.sha256(_canonical(steps)).hexdigest()}
    props["steps"] = steps
    source = contract["step_vocabulary"]["source"]
    allowed = steps["items"]["properties"]["operation_id"]["enum"]
    excluded = source["declarable_by"]["all_step_operation_ids_except"]
    source["declarable_by"] = [op for op in allowed if op not in excluded]
    assert _canonical(contract) == _canonical(as_published(original, allowed))
    assert len(_canonical(published)) < len(_canonical(original)), "Reuse exact declarations already in this HTTP request."


def test_scoped_catalog_keeps_specs_when_the_wire_defers_workflow_fields(tmp_path, monkeypatch):
    from tests.test_progressive_disclosure import exchange, replies
    from tests.test_research_preparation import CONTRACT, selected

    root, args, _ = selected(tmp_path)
    read = dict(args, operation_id="operation.multi_step", include_data_schema=True)
    (_, body), _, _, repo = exchange(root, monkeypatch, [(CONTRACT, read)])
    local, = [json.loads(e.payload["content"])["output"] for e in repo.get_branch("chain")
              if e.entry_type == "message" and e.payload.get("role") == "tool"]
    output = replies(body)[0]["output"]
    assert "proposal_fields" not in output, "Keep intent-only reads separate from full submission"
    assert CONTRACT in output["next_actions"] and output["binding_facts"]["two_observed_levels"] == ["arm"]
    assert "changes" not in offered(body)["run_operation"]["parameters"]["properties"]
    assert _canonical(output["contract"]) == _canonical(local["contract"]), "Never refer to an absent declaration"


@pytest.mark.parametrize("change", ["version", "owner", "changed_steps", "typed_value", "partial", "unknown_step"])
def test_unverified_or_incomplete_contracts_keep_their_original_fields(tmp_path, monkeypatch, change):
    repo, _, ask, original = _inspect(tmp_path, monkeypatch, ["model.genesis"])
    contract = original["contract"]
    steps = contract["editable_schema"]["properties"]["steps"]
    if change == "version":
        contract["schema_id"] = "operation.multi_step@future"
    elif change == "owner":
        contract["contract_owner"] = "other"
    elif change == "changed_steps":
        steps["description"] = "An independent rule"
    elif change == "typed_value":
        steps["minItems"] = True
    elif change == "partial":
        original["status"] = "partial"
    else:
        contract["step_vocabulary"]["unknown_step_operation_ids"] = ["unavailable"]
    _append(repo, original)
    sent = _receipt(ask("Review the inspection.", answered=False))
    assert _canonical(sent["output"]["contract"]) == _canonical(contract)
    assert "argument_types" not in sent["output"].get("proposal_fields", {})


@pytest.mark.parametrize("change", ["unknown", "duplicate", "reordered", "empty"])
def test_source_membership_must_round_trip_in_order(tmp_path, monkeypatch, change):
    repo, _, ask, original = _inspect(tmp_path, monkeypatch, ["model.genesis"])
    source = original["contract"]["step_vocabulary"]["source"]
    current = source["declarable_by"]
    source["declarable_by"] = {"unknown": current + ["future.step"], "duplicate": current + current[:1],
                               "reordered": current[::-1], "empty": []}[change]
    _append(repo, original)
    contract = _receipt(ask("Review the inspection.", answered=False))["output"]["contract"]
    assert contract["step_vocabulary"]["source"] == source


def test_withheld_contract_never_gets_an_outgoing_reference(tmp_path, monkeypatch):
    repo, _, ask, original = _inspect(tmp_path, monkeypatch, ["model.genesis"])
    save_policy(tmp_path, EgressPolicy(providers={"remote": frozenset()}))
    _append(repo, original)
    sent = _receipt(ask("Review the inspection.", answered=False))
    assert sent["egress_withheld"]
    assert "published_in" not in _canonical(sent).decode()


def test_explicit_receipt_lookup_restores_the_original_contract(tmp_path, monkeypatch):
    repo, registry, ask, original = _inspect(tmp_path, monkeypatch, ["model.genesis"])
    _append(repo, original)
    ask("Inspect.", answered=False)
    previous = _receipt(ask("Continue."))
    assert request_details(repo, registry, references=[previous["result_ref"]]).ok
    restored = _receipt(ask("Read the selected original.", answered=False))
    assert restored["output"] == original


@pytest.mark.parametrize("fault", ["branch", "tool", "foreign", "duplicate", "source", "version", "steps", "no_address", "orphan", "intervening"])
def test_unbound_inspection_never_supplies_proposal_fields(tmp_path, monkeypatch, fault):
    from workbench.agent.context import ContextBuilder
    from workbench.agent.model import ModelRequest, provider_request_parts
    from workbench.egress import egress_project, guard_outgoing_messages

    repo, registry, _, original = _inspect(tmp_path, monkeypatch, ["model.genesis"])
    if fault == "no_address":
        del original["inspected_address"]
    _append(repo, original)
    tools = deepcopy(registry.descriptors())
    run = next(tool for tool in tools if tool["tool_id"] == "run_operation")
    messages = ContextBuilder(repo).build("chain").messages
    assistant, reply = messages[-2:]
    call, = assistant["tool_calls"]
    if fault == "tool":
        tools.append(run)
    elif fault == "branch":
        branches = run["input_schema"]["oneOf"]
        branches.append(next(b for b in branches if b["properties"].get("operation_id", {}).get("const")
                             == original["operation"]["operation_id"]))
    elif fault == "foreign":
        call["tool_call_id"] = "other"
    elif fault == "duplicate":
        assistant["tool_calls"].append(call)
        messages.append(reply)
    elif fault in ("source", "no_address"):
        call["arguments"]["owner_run_id"] = "other"
    elif fault == "version":
        call["arguments"]["operation_version"] = "other"
    elif fault == "steps":
        call["arguments"]["step_operation_ids"] = ["statistical.explore"]
    elif fault == "orphan":
        messages.remove(assistant)
    else:
        messages.insert(-1, {"role": "user", "content": "New request"})
    wire, offered_tools = provider_request_parts(ModelRequest(messages=messages, tools=tools), reasoning_source=None)
    if fault in ("branch", "tool"):
        assert offered({"tools": offered_tools})["run_operation"]["parameters"] == run["input_schema"]
    assert all(REQUEST_RESULT_REF not in m for m in wire), "Require a matching inspection before reusing a schema"
    with egress_project(tmp_path):
        sent = guard_outgoing_messages(wire, base_url="https://offline.invalid")
    receipt = _receipt({"messages": sent})
    if fault in ("foreign", "duplicate", "orphan"):
        assert receipt["egress_withheld"]
    else:
        assert receipt["output"] == original


def test_single_requested_step_carries_registered_argument_types_in_the_actual_request(tmp_path, monkeypatch):
    repo, _, ask, original = _inspect(tmp_path, monkeypatch, ["statistical.explore"])
    _append(repo, original)
    output = _receipt(ask("Inspect the table.", answered=False))["output"]
    registered = original["contract"]["step_vocabulary"]["step_operations"]["statistical.explore"]
    step, = output["proposal_fields"]["argument_types"]["changes"]["steps"]
    assert step["operation_id"] == "statistical.explore"
    assert set(step["spec"]) == set(registered["required"])
    assert step["spec"], "Supply native types for required fields before a model constructs a call"


@pytest.mark.parametrize("fault", [{"error": "failed"}, {"bounded_recovery": {"retry": True}}])
def test_invalid_draft_does_not_restore_a_previous_inspection(tmp_path, monkeypatch, fault):
    from tests.test_v192_agent_request_inspected_proposal import project
    from tests.test_v192_agent_request_projection import append_result

    repo, registry, _ = setup(tmp_path, monkeypatch)
    append_result(repo, "chain", "inspect_operation_contract", "contract",
                  {"operation": {"operation_id": "model.rerun", "operation_version": "v1"}})
    repo.append("chain", "message", {"role": "assistant", "tool_calls": [
        {"tool_id": "update_plan", "tool_call_id": "edit", "arguments": {}}]})
    plan = {"status": "draft", "steps": [{"status": "pending", "operation_ids": ["model.rerun"]}]}
    repo.append("chain", "message", {"role": "tool", "name": "update_plan", "tool_call_id": "edit",
        "content": json.dumps({"ok": True, "output": {"saved": True, "plan": plan}, **fault})})
    assert "proposal_fields" not in project(repo, registry.descriptors(), tmp_path)
