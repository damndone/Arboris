"""The recovery that asks for completion bindings must expose their registered wire shape."""
import json

import pytest
from jsonschema import Draft202012Validator

from tests.test_v192_agent_request_projection import setup
from workbench.agent.model import ModelRequest, provider_request_parts


@pytest.mark.parametrize(("followup", "recovering"), [
    ([], True),
    ([{"role": "assistant", "content": "", "tool_calls": [
        {"tool_id": "update_plan", "tool_call_id": "edit", "arguments": {}}]},
      {"role": "tool", "tool_call_id": "edit", "name": "update_plan", "content": '{"ok":false}'}], True),
    ([{"role": "user", "content": "Ask an unrelated question."}], False),
])
def test_completion_result_schema_survives_one_repair_and_resets_on_another_question(tmp_path, monkeypatch, followup, recovering):
    _, registry, _ = setup(tmp_path, monkeypatch)
    tools = registry.descriptors()
    recovery = {"role": "user", "name": "workbench_completion_recovery", "content": "Bind the verified result."}
    _, specs = provider_request_parts(ModelRequest(messages=[recovery, *followup], tools=tools), reasoning_source=None)
    declared = next(t["function"] for t in specs if t["function"]["name"] == "update_plan")["parameters"]
    schema = declared["properties"]["completion_evidence"]
    if not recovering:
        assert schema == {"type": "object"}
        return
    registered = next(t for t in tools if t["tool_id"] == "update_plan")["input_schema"]
    assert schema == registered["properties"]["completion_evidence"]
    validator = Draft202012Validator(schema)
    ref = {"run_id": "derived", "artifact_id": "result-1"}
    assert validator.is_valid({"results": [ref]})
    assert not validator.is_valid({"bound_result": ref})
    assert not validator.is_valid({"results": [{**ref, "operation": "op", "step_id": "step"}]})
    assert "result-1" not in json.dumps(declared)
