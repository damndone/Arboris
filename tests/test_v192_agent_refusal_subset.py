"""Retain analyst control over data.subset's output columns."""
import asyncio
import copy
import json

import pytest

from tests.test_agent_tool_contract_recovery import _request
from workbench.agent.operations import OperationRegistry
from workbench.agent.toolsets import build_chain_tool_registry
from workbench.agent.workflow_contracts import validate_workflow_steps


def checked_request(steps):
    def check(args, context):
        validate_workflow_steps(args["changes"]["steps"])
        return {"validated": True}

    registry = build_chain_tool_registry(context_tools=(), proposal_tool_schema=OperationRegistry().proposal_tool_schema,
        update_plan=check, run_operation=check, plan_analysis=check, inspect_analysis_completion=check)
    args = {**_request(), "changes": {"steps": steps}}
    original = copy.deepcopy(args)
    result = asyncio.run(registry.execute({"tool_id": "run_operation", "tool_call_id": "subset",
                                            "arguments": args}, session_id="session"))
    assert args == original
    return result


def subset(id_):
    return {"step_id": id_, "operation_id": "data.subset", "spec": {"filters": []}}


def explore(id_):
    return {"step_id": id_, "operation_id": "statistical.explore",
            "spec": {"operation": "summarize", "selected_columns": ["customer_column"]}}


@pytest.mark.parametrize("prefix", [[], [explore("one"), explore("two")]])
def test_subset_feedback_identifies_the_missing_projection_in_the_supplied_workflow(prefix):
    result = checked_request([*prefix, subset("sensitive_step_id")])
    assert not result.ok and result.error == "OperationValidationError"
    detail, = result.error_details
    assert detail["path"] == f"arguments.changes.steps[{len(prefix)}].spec.columns"
    assert detail["retry_hint"]["arguments_patch"]["step_operation_ids"] == ["data.subset"]
    assert "columns to retain" in detail["message"] and "downstream" in detail["message"]
    assert not any(token in json.dumps(detail) for token in ("customer_column", "sensitive_step_id", "example_arguments"))


def test_two_missing_projections_are_not_attributed_to_a_unique_step():
    result = checked_request([subset("s1"), subset("s2")])
    assert not result.ok and "path" not in result.error_details[0]


def test_explicit_projection_survives_validation_and_other_errors_remain_distinct():
    step = subset("subset")
    step["spec"]["columns"] = ["chosen_column"]
    assert checked_request([step]).ok
    step["spec"]["columns"] = []
    result = checked_request([step])
    assert not result.ok and "retry_hint" not in result.error_details[0]
