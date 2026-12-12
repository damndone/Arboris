"""The same HTTP request carries one exact workflow declaration and the full inspected evidence."""
import asyncio
from copy import deepcopy
import hashlib
import json

import pytest

from tests.test_agent_context_tools import _write_project_run
from tests.test_v192_agent_request_projection import offered, request_details, setup
from workbench.egress import EgressPolicy, save_policy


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
    assert _canonical(contract) == _canonical(original)
    assert len(_canonical(published)) < len(_canonical(original)), "Reuse exact declarations already in this HTTP request."


def test_scoped_catalog_reuses_steps_without_adding_full_proposal_fields(tmp_path, monkeypatch):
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
    _check_contract(body, output["contract"], local["contract"])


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


@pytest.mark.parametrize("ambiguity", ["branch", "tool"])
def test_conflicting_declarations_do_not_replace_inspected_fields(tmp_path, monkeypatch, ambiguity):
    from workbench.agent.context import ContextBuilder
    from workbench.agent.model import ModelRequest, provider_request_parts
    from workbench.egress import egress_project, guard_outgoing_messages

    repo, registry, _, original = _inspect(tmp_path, monkeypatch, ["model.genesis"])
    _append(repo, original)
    tools = deepcopy(registry.descriptors())
    run = next(tool for tool in tools if tool["tool_id"] == "run_operation")
    if ambiguity == "tool":
        tools.append(run)
    else:
        branches = run["input_schema"]["oneOf"]
        branches.append(next(b for b in branches if b["properties"].get("operation_id", {}).get("const")
                             == original["operation"]["operation_id"]))
    messages = ContextBuilder(repo).build("chain").messages
    wire, _ = provider_request_parts(ModelRequest(messages=messages, tools=tools), reasoning_source=None)
    with egress_project(tmp_path):
        sent = guard_outgoing_messages(wire, base_url="https://offline.invalid")
    assert _receipt({"messages": sent})["output"] == original
