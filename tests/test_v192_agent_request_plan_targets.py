import json

import pytest
from jsonschema import Draft202012Validator

from tests.test_v192_agent_request_projection import setup
from workbench.agent.model import ModelRequest, provider_request_parts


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
    assert plan["properties"]["completion_evidence"] == {"type": "object"}
    expanded = ModelRequest(tools=registry.descriptors(), expanded_tool_schemas=frozenset({"update_plan"}))
    _, detailed_tools = provider_request_parts(expanded, reasoning_source=None)
    registered = next(tool["input_schema"] for tool in registry.descriptors() if tool["tool_id"] == "update_plan")
    assert _parameters(detailed_tools) == registered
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
    assert len(json.dumps(tools, separators=(",", ":"), ensure_ascii=False).encode()) < 13_000


def test_compact_lookup_signatures_keep_each_registered_field_type_and_optionality(tmp_path, monkeypatch):
    _, registry, ask = setup(tmp_path, monkeypatch)
    descriptors = {tool["tool_id"]: tool for tool in registry.descriptors()}
    tools = {item["function"]["name"]: item["function"] for item in ask("Show the available tools.")["tools"]}
    assert "default type string" in tools["inspect_request_details"]["description"]
    for name in ("inspect_data_schema", "export_dataset", "show_chart", "read_project_conversation"):
        schema = descriptors[name]["input_schema"]
        signature = []
        for field, spec in schema["properties"].items():
            label = field if field in schema.get("required", ()) else field + "?"
            kind = spec.get("type", "value")
            signature.append(label if kind == "string" else f"{label}:{kind}")
        assert ",".join(signature) in tools[name]["description"]
