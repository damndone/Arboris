"""The run_operation declaration the model sees carries only the operations it can call.

2026-11-13: the declaration was 38 KB of every request, and half of it was full branches for typed
operations outside the envelope's operation_id enum (seven data.* ones), which no call could
select. Callable operations keep their whole contract; the validator alone also accepts a proposal_ref or
plan_step_id sent with or beside it, which the handler checks against the proposal it names.
"""
from __future__ import annotations

import json

from tests.test_read_only_analysis import _Fixture


def _schemas(tmp_path):
    runtime = _Fixture(tmp_path / "project")
    registry = runtime.orchestrator.tool_registry("chain-a")
    definition = registry._definitions["run_operation"]
    sent = next(tool for tool in registry.descriptors() if tool["tool_id"] == "run_operation")["input_schema"]
    return definition, sent


def _branches(schema):
    return {branch["properties"]["operation_id"]["const"]: branch for branch in schema["oneOf"]
            if "const" in branch.get("properties", {}).get("operation_id", {})}


def test_every_callable_operation_keeps_its_whole_contract(tmp_path):
    definition, sent = _schemas(tmp_path)
    full, model = _branches(definition.input_schema), _branches(sent)
    callable_ids = set(definition.input_schema["properties"]["operation_id"]["enum"])
    assert set(model) == callable_ids
    for operation in callable_ids:
        branch = dict(full[operation])
        assert branch.pop("not") == {"required": ["proposal_ref", "plan_step_id"]}
        properties = dict(branch["properties"])
        assert properties.pop("proposal_ref") == definition.input_schema["properties"]["proposal_ref"]
        assert properties.pop("plan_step_id") == definition.input_schema["properties"]["plan_step_id"]
        assert model[operation] == {**branch, "properties": properties}


def test_only_uncallable_operations_and_the_legacy_reference_are_left_out(tmp_path):
    definition, sent = _schemas(tmp_path)
    full = definition.input_schema
    callable_ids = set(full["properties"]["operation_id"]["enum"])
    assert set(_branches(full)) > callable_ids
    assert set(_branches(sent)) == callable_ids
    named = {key: full["properties"][key] for key in (
        "operation_id", "operation_version", "target", "preconditions", "evidence_refs", "expected_effect", "risks")}
    selectors = [b for b in full["oneOf"] if "const" not in b["properties"].get("operation_id", {})]
    [legacy] = [b for b in selectors if b["required"] == ["proposal_ref"]]
    assert legacy == {"type": "object", "required": ["proposal_ref"],
                      "properties": {"proposal_ref": full["properties"]["proposal_ref"], **named},
                      "additionalProperties": False}
    sent_selectors = [b for b in sent["oneOf"] if "operation_id" not in b["properties"]]
    assert sent_selectors == [{**b, "properties": {k: v for k, v in b["properties"].items() if k not in named}}
                              for b in selectors if b != legacy]
    properties = dict(full["properties"])
    properties.pop("proposal_ref")
    assert {k: v for k, v in sent.items() if k != "oneOf"} == {
        **{k: v for k, v in full.items() if k != "oneOf"}, "properties": properties}


def test_the_declaration_sent_is_shorter(tmp_path):
    definition, sent = _schemas(tmp_path)
    assert len(json.dumps(sent)) < 0.7 * len(json.dumps(definition.input_schema))
