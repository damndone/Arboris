"""Schema admission cache retains exact content, mutation and error boundaries."""
import asyncio
import json
from copy import deepcopy

import pytest
from jsonschema.exceptions import SchemaError

from workbench.agent import tools


def definition(schema, name="inspect"):
    return tools.ToolDefinition(name, "v1", schema, "none", lambda args, ctx: {})


def test_tool_execution_validates_each_distinct_input_once_and_rechecks_wrapped_strings(monkeypatch):
    schema = {"type": "object", "properties": {
        "keys": {"type": "array", "items": {"type": "string", "minLength": 2}}}}
    passes = []
    registry = tools.ToolRegistry()
    registry.register(definition(schema))
    original = tools.Draft202012Validator.iter_errors

    def count(validator, instance, *args, **kwargs):
        if validator.schema is schema:
            passes.append(deepcopy(instance))
        return original(validator, instance, *args, **kwargs)

    monkeypatch.setattr(tools.Draft202012Validator, "iter_errors", count)
    for value, ok in [(["ab"], True), (3, False), ("ab", True), ("x", False)]:
        passes.clear()
        submitted = {"keys": value}
        call = {"tool_id": "inspect", "tool_call_id": "c", "arguments": submitted}
        result = asyncio.run(registry.execute(call, session_id="test"))
        assert result.ok is ok
        assert passes == [{"keys": value}] + ([{"keys": [value]}] if isinstance(value, str) else [])
        assert submitted == {"keys": value}


@pytest.fixture
def checked(monkeypatch):
    cache = getattr(tools, "_SCHEMA_CHECK_CACHE", None)
    if cache is not None:
        cache.clear()
    calls = []
    original = tools.Draft202012Validator.check_schema
    def check(schema):
        calls.append(deepcopy(schema))
        return original(schema)
    monkeypatch.setattr(tools.Draft202012Validator, "check_schema", check)
    yield calls
    if cache is not None:
        cache.clear()


def test_published_descriptors_do_not_alias_the_registry_or_its_runtime_contract():
    schema = {"type": "object", "properties": {"field": {"type": "number"}}}
    registry = tools.ToolRegistry()
    registry.register(definition(schema))
    registry.descriptors()[0]["input_schema"]["properties"]["field"].clear()
    assert schema["properties"]["field"] == {"type": "number"}, "Keep caller edits outside validation and recovery"


def test_same_content_across_registries_is_admitted_once(checked):
    schema = {"type": "object", "properties": {"lags": {"type": "array", "items": {"type": "integer"}}}}
    tools.ToolRegistry().register(definition(schema))
    tools.ToolRegistry().register(definition(deepcopy(schema)))
    assert len(checked) == 1


def test_nested_mutation_requires_new_schema_check(checked):
    schema = {"type": "object", "properties": {"x": {"type": "integer"}}}
    tools.ToolRegistry().register(definition(schema))
    schema["properties"]["x"]["type"] = "string"
    tools.ToolRegistry().register(definition(schema))
    assert len(checked) == 2
    assert tools.validation_details(schema, {"x": 7})[0]["path"] == "x"
    assert tools.validation_details(schema, {"x": "seven"}) == []


def test_mutation_to_invalid_schema_is_never_hidden_by_cache(checked):
    schema = {"type": "object", "properties": {"x": {"type": "integer"}}}
    tools.ToolRegistry().register(definition(schema))
    schema["properties"]["x"]["type"] = "invalid-type"
    for _ in range(2):
        with pytest.raises(SchemaError) as error:
            tools.ToolRegistry().register(definition(schema))
        assert list(error.value.path) == ["properties", "x", "type"]
    assert len(checked) == 3


def test_invalid_errors_are_not_cached_or_converted(checked):
    schema = {"type": "invalid-type"}
    errors = []
    for _ in range(2):
        with pytest.raises(SchemaError) as error:
            tools.ToolRegistry().register(definition(schema))
        errors.append((type(error.value), str(error.value), list(error.value.path)))
    assert errors[0] == errors[1]
    assert len(checked) == 2


def test_positive_cache_is_bounded_and_eviction_rechecks(checked):
    for index in range(129):
        tools.ToolRegistry().register(definition({"type": "object", "title": str(index)}))
    assert len(tools._SCHEMA_CHECK_CACHE) == 128
    tools.ToolRegistry().register(definition({"type": "object", "title": "0"}))
    assert len(checked) == 130


def test_non_plain_schema_is_checked_without_cache(checked):
    class Schema(dict):
        pass
    schema = Schema(type="object")
    tools.ToolRegistry().register(definition(schema))
    tools.ToolRegistry().register(definition(schema))
    assert len(checked) == 2


def test_integer_object_keys_cannot_collide_with_text_keys(checked):
    for schema in ({"x-custom": {1: "one"}}, {"x-custom": {"1": "one"}}):
        tools.ToolRegistry().register(definition(schema))
    assert len(checked) == 2


@pytest.mark.parametrize("notes,budget", [(False, 160), (False, 1), (True, 50), (True, 1)])
def test_complete_tool_output_obeys_budget_and_reads_the_unprojected_value_once(notes, budget):

    class Payload(dict):
        encodings = 0

        def items(self):
            self.encodings += 1
            return super().items()

    payload = Payload(evidence="x" if notes else "x" * 400)

    def read(args, context):
        if notes:
            tools.tool_note("source address was normalized by the server")
        return payload

    registry = tools.ToolRegistry()
    registry.register(tools.ToolDefinition("inspect", "v1", {"type": "object"}, "none", read, max_output_budget=budget))
    result = asyncio.run(registry.execute({"tool_id": "inspect", "tool_call_id": "c"}, session_id="test"))
    if result.ok:
        assert budget > 1
        assert len(json.dumps(result.output, ensure_ascii=False, sort_keys=True)) <= budget
        assert result.output["status"] == "partial"
    else:
        assert result.error == "tool_output_budget_exceeded"
    assert payload.encodings == (0 if notes else 1)
    assert "workbench_notes" not in payload


def test_schema_unions_are_expanded_once_per_object_and_lift_respects_every_branch():
    class Union(dict):
        visits = 0

        def get(self, name, default=None):
            if name == "oneOf":
                self.visits += 1
            return super().get(name, default)

    fields = {str(i): {"type": "string"} for i in range(120)}
    schema = Union(oneOf=[{"properties": fields}, {"properties": {"0": {"type": "null"}}}])
    dropped = []
    assert tools._without_nulls([schema], dict.fromkeys(fields), "", dropped) == {"0": None}
    assert dropped == list(fields)[1:]
    assert schema.visits == 1
    inner = Union(anyOf=[{"properties": {"0": {}}, "additionalProperties": False}])
    tool = definition({"properties": {**fields, "changes": inner}})
    submitted = {"changes": dict.fromkeys(fields, "a")}
    lifted = tools._lift_misplaced_fields(tool, submitted)
    assert lifted["changes"] == {"0": "a"} and len(lifted) == 120
    assert len(submitted["changes"]) == 120
    assert inner.visits == 1
    inner["anyOf"].append({"properties": {"x": {}}})
    assert tools._lift_misplaced_fields(tool, submitted) == submitted


def test_rejected_target_never_returns_an_over_budget_recovery_payload():
    from workbench.analysis_loop.lifecycle import AnalysisLoopSelectionError

    def reject(args, context):
        raise AnalysisLoopSelectionError("Invalid target", code="invalid_target", details={"recovery": {"source": "a"}})

    registry = tools.ToolRegistry()
    registry.register(tools.ToolDefinition("check", "v1", {"type": "object"}, "none", reject, max_output_budget=1))
    result = asyncio.run(registry.execute({"tool_id": "check", "tool_call_id": "id"}, session_id="test"))
    assert not result.ok and result.error == "invalid_target"
    assert result.output is None


@pytest.mark.parametrize("invalid", [None, False, "", 0, []])
def test_explicit_invalid_arguments_never_execute_or_replay_as_an_empty_object(invalid):
    from workbench.agent.model import _to_openai_wire_messages

    calls = []
    registry = tools.ToolRegistry()
    registry.register(tools.ToolDefinition("inspect", "v1", {"type": "object"}, "none", lambda a, c: calls.append(a)))
    call = {"tool_id": "inspect", "tool_call_id": "id", "arguments": invalid}
    result = asyncio.run(registry.execute(call, session_id="test"))
    assert result.error == "invalid_tool_arguments" and not calls
    wire = _to_openai_wire_messages([{"role": "assistant", "tool_calls": [call]}])
    assert wire[0]["tool_calls"][0]["function"]["arguments"] == json.dumps(invalid)


def test_project_oversized_lists_without_reencoding_all_items():
    class Rows(list):
        visited = 0

        def __iter__(self):
            for item in super().__iter__():
                self.visited += 1
                yield item

    rows = Rows(range(1000))
    result = tools._bounded_tool_output(rows, 200)
    assert result and result == rows[:len(result)] and tools._json_size(result) <= 200
    assert rows.visited <= len(rows) + len(result) + 1
