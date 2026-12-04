"""Reads default to the conversation's head and hand back the address a run_operation copies (2026-12-04).

On current code a third of the Agent's tool calls failed in the QR55 exploratory round; most were reads missing
active_head_run_id and run_operation calls missing target or preconditions values the Agent had just read.
"""
import pytest

from tests.test_v192_agent_prefetch_completed_head import NODE, OWNER, discover, setup_read
from workbench.agent.context_tools_support.registration import inspected_address, with_inspected_address
from workbench.agent.context_tools_support.tool_specs import chain_tool_specs
from workbench.agent.tools import ADDRESS_READERS, ToolDefinition, validation_details

PINS = {"active_head_run_id": "run-a", "context_version": "node-operation-context/v1",
        "context_fingerprint": "nocv1:1", "owner_resolution": "active_head_contains_node"}


def test_no_chain_read_requires_the_head():
    specs = chain_tool_specs(top_level_operation_ids=[])
    reads = [spec for spec in specs.values() if spec.get("side_effect", "none") == "none"
             and "active_head_run_id" in spec["input_schema"].get("properties", {})]
    assert len(reads) >= 12
    for spec in reads:
        assert "active_head_run_id" not in spec["input_schema"].get("required", ())


@pytest.mark.parametrize("tool", ["inspect_data_schema", "inspect_node_context", "inspect_completed_operations"])
def test_a_read_without_the_head_equals_the_read_with_it_and_carries_the_address(tmp_path, tool):
    registry, _ = setup_read(tmp_path)
    implicit = discover(registry, {"owner_run_id": OWNER, "op_node_id": NODE}, tool=tool)
    explicit = discover(registry, {"owner_run_id": OWNER, "op_node_id": NODE, "active_head_run_id": OWNER}, tool=tool)
    assert implicit.ok and explicit.ok
    assert {k: v for k, v in implicit.output.items() if k != "workbench_notes"} == explicit.output
    address = implicit.output.get("inspected_address")
    if tool != "inspect_completed_operations":
        assert address["target"] == {"run_id": OWNER, "node_ref": NODE}
        assert address["preconditions"] == {key: implicit.output[key] for key in PINS}


def test_a_session_without_a_managed_chain_must_still_name_the_head(tmp_path):
    registry, _ = setup_read(tmp_path, create_chain=False)
    result = discover(registry, {"owner_run_id": OWNER, "op_node_id": NODE}, tool="inspect_data_schema")
    assert not result.ok


def test_the_address_needs_every_pin_and_never_replaces_one():
    output = {"owner_run_id": "run-a", "op_node_id": NODE, **PINS}
    assert inspected_address(output) == {"target": {"run_id": "run-a", "node_ref": NODE}, "preconditions": PINS}
    for key in ("owner_run_id", "op_node_id", *PINS):
        assert inspected_address({**output, key: ""}) is None
    assert inspected_address({**output, "inspected_address": {}}) is None
    assert inspected_address(["not", "a", "dict"]) is None


def test_only_synchronous_reads_are_addressed():
    output = {"owner_run_id": "run-a", "op_node_id": NODE, **PINS}
    read = ToolDefinition(tool_id="read", version="v1", input_schema={"type": "object"}, side_effect="none",
                          handler=lambda arguments, context: dict(output))
    write = ToolDefinition(tool_id="write", version="v1", input_schema={"type": "object"}, side_effect="proposal",
                           handler=lambda arguments, context: dict(output))
    assert "inspected_address" in with_inspected_address(read).handler({}, None)
    assert with_inspected_address(write) is write


SCHEMA = {"type": "object", "required": ["operation_id", "target", "preconditions", "changes"],
          "properties": {"operation_id": {"type": "string"},
                         "target": {"type": "object", "required": ["run_id", "node_ref"],
                                    "properties": {"run_id": {"type": "string"}, "node_ref": {"type": "string"}}},
                         "preconditions": {"type": "object", "required": sorted(PINS),
                                           "properties": {key: {"type": "string"} for key in PINS}},
                         "changes": {"type": "object", "required": ["column"],
                                     "properties": {"column": {"type": "string"}}}}}


@pytest.mark.parametrize("arguments", [
    {"operation_id": "x", "target": {"run_id": "r", "node_ref": "n"}, "changes": {"column": "c"}},
    {"operation_id": "x", "target": {"run_id": "r"}, "preconditions": PINS, "changes": {"column": "c"}},
    {"operation_id": "x", "target": {"run_id": "r", "node_ref": "n"}, "preconditions": {"context_version": "v"},
     "changes": {"column": "c"}},
])
def test_a_missing_address_field_points_to_inspected_address_of_an_offered_read(arguments):
    hints = [detail.get("retry_hint") for detail in validation_details(SCHEMA, arguments, address_readers=ADDRESS_READERS)]
    assert sum("inspected_address" in str(hint) for hint in hints) == 1
    [hint] = [hint for hint in hints if hint]
    assert "inspect_node_context or inspect_data_schema" in hint
    only_schema = validation_details(SCHEMA, arguments, address_readers=("inspect_data_schema",))
    assert any("from your latest inspect_data_schema result" in str(d.get("retry_hint")) for d in only_schema)
    assert not any("inspected_address" in str(d.get("retry_hint")) for d in validation_details(SCHEMA, arguments))


def test_other_missing_fields_get_no_address_hint():
    arguments = {"operation_id": "x", "target": {"run_id": "r", "node_ref": "n"}, "preconditions": PINS, "changes": {}}
    assert not any("inspected_address" in str(detail.get("retry_hint"))
                   for detail in validation_details(SCHEMA, arguments, address_readers=ADDRESS_READERS))


def test_a_missing_node_names_the_runs_single_node_of_that_kind():
    from workbench.agent.context_tools_support.node_tools import only_node_of_kind

    valid = ["model:panel_ols_1", "report:html", "stage:cleaned", "stage:raw"]
    assert "The only model node in this run is model:panel_ols_1" in only_node_of_kind("model:ols_1", valid)
    assert only_node_of_kind("stage:missing", valid) == ""
    assert only_node_of_kind("model:panel_ols_1", valid) == ""
    assert only_node_of_kind("var:x", valid) == ""
