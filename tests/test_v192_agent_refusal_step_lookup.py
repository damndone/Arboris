"""Inspecting an explicitly listed workflow child consumes one of twelve slots."""
import asyncio

import pytest

from tests.test_agent_context_tools import _write_project_run
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.tools import ToolRegistry
from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS


@pytest.fixture
def lookup(tmp_path):
    _write_project_run(tmp_path)
    provider = NodeOperationContextProvider(tmp_path)
    registry = ToolRegistry()
    for tool in provider.tool_definitions(chain_id="chain-a", session_id="session"):
        registry.register(tool)

    def read(operation_id, requested, head="run-a"):
        return asyncio.run(registry.execute({
            "tool_call_id": "contracts", "tool_id": "inspect_operation_contract",
            "arguments": {"operation_id": operation_id, "operation_version": "v1",
                          "step_operation_ids": requested, "owner_run_id": "run-a",
                          "op_node_id": "model:ols_1", "active_head_run_id": head}
        }, session_id="session"))

    return read


def test_named_child_already_in_full_list_reads_the_same_twelve_contracts(lookup):
    child = "model.joint_f_test"
    others = [step for step in WORKFLOW_STEP_SPEC_CONTRACTS if step != child]
    requested = [*others[:11], child]
    direct = lookup("operation.multi_step", requested)
    assert direct.ok
    aliased = lookup(child, requested)
    assert aliased.ok
    assert aliased.output["contract"] == direct.output["contract"]
    assert list(aliased.output["contract"]["step_vocabulary"]["step_operations"]) == requested
    assert not lookup(child, others[:12]).ok
    assert not lookup(child, [*requested, child]).ok
    assert not lookup(child, requested, head="stale").ok


@pytest.mark.parametrize("invalid", [{"x": 1}, 42])
def test_malformed_step_list_is_rejected_as_for_the_parent(lookup, invalid):
    for operation in ("operation.multi_step", "model.joint_f_test"):
        result = lookup(operation, invalid)
        assert not result.ok and result.error == "invalid_tool_arguments"


def test_single_string_keeps_the_whole_requested_step_name(lookup):
    result = lookup("model.joint_f_test", "model.genesis")
    assert result.ok
    vocabulary = result.output["contract"]["step_vocabulary"]
    assert list(vocabulary["step_operations"]) == ["model.joint_f_test", "model.genesis"]
    assert "unknown_step_operation_ids" not in vocabulary


def test_a_null_step_list_is_read_as_not_given(lookup):
    """Approved 2026-12-10: a null for a field that never takes null is read as not given."""
    for operation in ("operation.multi_step", "model.joint_f_test"):
        assert lookup(operation, None).ok
