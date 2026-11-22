"""Missing input tables remain a workflow-author decision."""
import copy

import pytest

from tests.test_v192_agent_refusal_subset import checked_request


def producer(name):
    return {"step_id": name, "operation_id": "data.subset", "spec": {"columns": ["private_column"]}}


def consumer(depends_on):
    return {"step_id": "consumer_id", "operation_id": "model.genesis", "depends_on": depends_on,
            "spec": {"model_family": "ols", "branches": [{"branch_id": "primary", "outcome": "y", "predictors": ["x"]}]}}


@pytest.mark.parametrize("independent", [True, False])
def test_source_guidance_identifies_the_consumer_without_selecting_one_of_its_tables(independent):
    first = producer("first_private_id")
    if independent:
        second = producer("second_private_id")
        final = consumer([first["step_id"], second["step_id"]])
    else:
        second = {"step_id": "inspection", "operation_id": "statistical.explore",
                  "depends_on": [first["step_id"]], "spec": {"operation": "summarize", "selected_columns": ["x"]}}
        final = consumer([second["step_id"]])
    args = [first, second, final]
    original = copy.deepcopy(args)
    result = checked_request(args)
    assert not result.ok and result.error == "OperationValidationError" and args == original
    detail, = result.error_details
    assert detail["path"] == "arguments.changes.steps[2].spec.source"
    assert "from_step" in detail["message"] and "produced_dataset" in detail["message"]
    assert "depends_on" in detail["message"] and "independent" in detail["message"]
    assert detail["retry_hint"]["arguments_patch"]["step_operation_ids"] == ["model.genesis"]
    assert all(name not in str(detail) for name in ("first_private_id", "second_private_id", "private_column"))
    if independent:
        final["spec"]["source"] = {"from_step": first["step_id"], "output": "produced_dataset"}
        rejected = checked_request(args)
        assert not rejected.ok and "path" not in rejected.error_details[0]
        second["spec"]["source"] = {"from_step": first["step_id"], "output": "produced_dataset"}
        final["spec"]["source"] = {"from_step": second["step_id"], "output": "produced_dataset"}
    else:
        final["spec"]["source"] = {"from_step": first["step_id"], "output": "produced_dataset"}
    assert checked_request(args).ok
