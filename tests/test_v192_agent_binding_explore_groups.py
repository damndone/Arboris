"""Workflow admission distinguishes grouping syntax from source-column availability."""

import pandas as pd
import pytest

from tests.test_data_column_cast import _source_project
from tests.test_workflow_runtime import _compile
from workbench.agent.workflow_runtime import build_workflow_step_executor
from workbench.contracts.common.errors import OperationValidationError


def _steps(group_by):
    return [{"step_id": "inventory", "operation_id": "statistical.explore",
             "spec": {"operation": "summarize", "selected_columns": ["stock"],
                      "options": {"group_by": group_by}}}]


@pytest.mark.parametrize("bad_key", [["region", "quarter"], [], 2])
def test_explore_refuses_group_shape_before_source_lookup(bad_key):
    frame = pd.DataFrame(columns=["region", "quarter", "stock"])
    with pytest.raises(OperationValidationError) as refused:
        _compile(("source", "sheet"), frame, workflow_id="inventory", steps=_steps(bad_key))
    message = str(refused.value)
    assert "statistical.explore spec.options.group_by" in message
    assert "one column name" in message and "data.aggregate" in message
    assert "missing column" not in message


def test_single_group_resolves_and_executes_and_a_missing_key_is_named(tmp_path):
    frame = pd.DataFrame({"region": ["west", "west", "east"], "stock": [6, 8, 10]})
    project, run, artifact = _source_project(tmp_path, frame)
    draft = _compile((run, artifact), frame, workflow_id="inventory", steps=_steps("region"))
    result = build_workflow_step_executor(project, draft)(draft.steps[0], {}).payload["result"]
    assert result["group_by"] == "region"
    assert {g["value"]: g["filtered_row_count"] for g in result["groups"]} == {"east": 1, "west": 2}

    with pytest.raises(OperationValidationError, match=r"missing column\(s\): district"):
        _compile((run, artifact), frame, workflow_id="inventory", steps=_steps("district"))
