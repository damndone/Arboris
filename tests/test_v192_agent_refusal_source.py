"""Keep subset column scope and require one unambiguous input table."""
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
def test_a_subset_that_names_no_columns_keeps_them_all(prefix):
    """Interface audit R3: 32 live refusals asked the Agent to list every column of a table to filter its rows."""
    assert checked_request([*prefix, subset("rows"), subset("more_rows")]).ok


def test_explicit_projection_survives_validation_and_other_errors_remain_distinct():
    step = subset("subset")
    step["spec"]["columns"] = ["chosen_column"]
    assert checked_request([step]).ok
    step["spec"]["columns"] = []
    result = checked_request([step])
    assert not result.ok and "retry_hint" not in result.error_details[0]


def _fit_after(subset_spec):
    return [{"step_id": "rows", "operation_id": "data.subset", "spec": subset_spec},
            {"step_id": "fit", "operation_id": "model.genesis", "depends_on": ["rows"],
             "spec": {"model_family": "ols", "branches": [{"branch_id": "main", "outcome": "y", "predictors": ["x"]}]}}]


def test_a_step_after_a_subset_that_names_no_columns_reads_every_input_column():
    """Replay of 22ee4cf2: compile checks saw no columns after such a subset ("Columns it can read: .")."""
    validate_workflow_steps(_fit_after({"filters": [{"column": "g", "op": "eq", "value": 1}]}),
                            available_columns=["g", "x", "y"])


def test_a_step_after_a_subset_that_names_columns_reads_only_those():
    from workbench.contracts.common.errors import OperationValidationError
    with pytest.raises(OperationValidationError, match="missing column"):
        validate_workflow_steps(_fit_after({"columns": ["g", "y"], "filters": []}), available_columns=["g", "x", "y"])


def test_a_missing_name_close_to_one_readable_column_is_named_for_the_agent_to_check():
    """Replay of 22ee4cf2 (qrdata 403): the data truncates family names; the Agent wrote them in full."""
    from workbench.contracts.common.errors import OperationValidationError
    step = {"step_id": "corr", "operation_id": "statistical.explore",
            "spec": {"operation": "summarize", "selected_columns": ["acciaiuoli", "castellano", "pkb", "medici"]}}
    with pytest.raises(OperationValidationError) as refused:
        validate_workflow_steps([step], available_columns=["acciaiuol", "castellan", "medici", "pka", "pkc"])
    text = str(refused.value)
    assert "acciaiuoli -> acciaiuol" in text and "castellano -> castellan" in text and "pkb ->" not in text


def test_a_field_another_step_of_the_family_declares_names_that_step_and_how_to_chain_it():
    """Panel qr55-ask-4684a355 (381): data.aggregate was sent filters four times."""
    import pytest

    from workbench.agent.workflow_contract_parts.validation import _field_of_a_sibling_step
    from workbench.contracts.common.errors import OperationValidationError
    from workbench.agent.workflow_contract_parts import validation

    assert _field_of_a_sibling_step("data.aggregate", ["filters"]).startswith(" filters is a field of data.subset:")
    assert _field_of_a_sibling_step("data.aggregate", ["no_such_field"]) == ""
    with pytest.raises(OperationValidationError, match="filters is a field of data.subset"):
        validation._validate_step_spec("data.aggregate", {
            "group_by": ["g"], "aggregations": [{"column": "x", "func": "sum", "output": "s"}],
            "filters": [{"column": "g", "op": "eq", "value": "a"}]})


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
