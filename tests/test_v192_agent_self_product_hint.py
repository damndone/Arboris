"""Explain and recover self-product terms using the same declared semantics."""


import pytest

from tests.operation_request_fixtures import call_tool, tool_definition
from workbench.agent.operations import OperationRegistry
from workbench.agent.self_product_correction import corrected_self_product_changes
from workbench.agent.tools import ToolRegistry
from workbench.agent.workflow_contract_parts.validation import _schema_leaf_mismatch, _validate_step_spec
from workbench.agent.workflow_contracts import validate_workflow_steps
from workbench.contracts.common.errors import OperationValidationError


HINT = 'polynomials [{"column": "experience", "degree": 2}]'


def recipe(operation, inputs, parameters):
    return {"inputs": inputs, "output": "exp2", "parameters": parameters, "recipe_id": "exp2",
            "recipe_operation_id": operation}


@pytest.mark.parametrize("spec", [
    recipe("interaction", ["experience", "experience"], {"left": "experience", "right": "experience"}),
    recipe("interaction", ["experience"], {"left": "experience", "right": "experience"}),
    recipe("derived_variable", ["experience"], {"operator": "multiply"}),
])
def test_self_product_refusal_names_the_polynomial_term(spec):
    with pytest.raises(OperationValidationError) as refused:
        _validate_step_spec("data.feature_recipe", spec)
    assert HINT in str(refused.value) and "too short" not in str(refused.value)


def test_a_product_of_two_columns_is_still_accepted():
    _validate_step_spec("data.feature_recipe", recipe("interaction", ["experience", "education"],
                                                      {"left": "experience", "right": "education"}))


@pytest.mark.parametrize(("value", "schema", "message"), [
    (["a", "a"], {"type": "array", "minItems": 1, "uniqueItems": True}, "x must not contain duplicates"),
    ([], {"type": "array", "minItems": 1}, "x needs at least 1 item(s)"),
    (["a", "b", "c"], {"type": "array", "maxItems": 2}, "x allows at most 2 item(s)"),
])
def test_list_refusal_names_the_violated_bound(value, schema, message):
    assert _schema_leaf_mismatch(value, schema, "x") == message


FEATURE_SQUARE = {"step_id": "square", "depends_on": [], "operation_id": "data.feature_recipe",
                  "spec": {"inputs": ["x", "x"], "output": "x_sq", "parameters": {"operator": "multiply"},
                           "recipe_id": "x_sq", "recipe_operation_id": "derived_variable"}}
DERIVED_SQUARE = {"step_id": "square", "operation_id": "statistical.derive_numeric",
                  "spec": {"recipes": [{"input_columns": ["x", "x"], "operator": "multiply", "output_name": "x_sq"}]}}


def _ols(step_id, predictors, **spec):
    return {"step_id": step_id, "operation_id": "model.ols",
            "spec": {"outcome": "y", "predictors": predictors, **spec}}


def test_a_derived_square_used_as_a_predictor_becomes_a_polynomial_and_its_step_goes():
    changes = {"steps": [FEATURE_SQUARE, {**_ols("fit", ["z", "x", "x_sq"]), "depends_on": ["square"]}]}
    corrected = corrected_self_product_changes(changes)
    assert corrected == {"steps": [{**_ols("fit", ["z", "x"], polynomials=[{"column": "x", "degree": 2}]),
                                    "depends_on": []}]}
    assert changes["steps"][0] is FEATURE_SQUARE and FEATURE_SQUARE["spec"]["inputs"] == ["x", "x"]


def test_only_the_square_recipe_leaves_a_step_that_derives_more_and_sources_move_upstream():
    log = {"input_columns": ["w"], "operator": "natural_log", "output_name": "log_w"}
    derive = {**DERIVED_SQUARE, "spec": {"recipes": [log, *DERIVED_SQUARE["spec"]["recipes"]]}}
    alone = {**DERIVED_SQUARE, "step_id": "alone", "spec": {**DERIVED_SQUARE["spec"], "source": {"from_step": "base"}}}
    changes = {"steps": [derive, alone,
                         _ols("fit", ["x"], polynomials=[{"column": "x", "degree": 2}],
                              source={"from_step": "alone", "output": "produced_dataset"})]}
    corrected = corrected_self_product_changes(changes)
    assert corrected["steps"][0]["spec"]["recipes"] == [log]
    assert [step["step_id"] for step in corrected["steps"]] == ["square", "fit"]
    assert corrected["steps"][1]["spec"]["source"] == {"from_step": "base"}
    assert corrected["steps"][1]["spec"]["polynomials"] == [{"column": "x", "degree": 2}]


@pytest.mark.parametrize("changes", [
    {"steps": [FEATURE_SQUARE, {"step_id": "table", "operation_id": "statistical.explore",
                                "spec": {"operation": "describe", "selected_columns": ["x_sq"]}}]},
    {"steps": [_ols("fit", ["x"])]},
    {"steps": "not a list"},
])
def test_no_correction_when_the_square_is_read_outside_a_predictor_list_or_absent(changes):
    assert corrected_self_product_changes(changes) is None


def test_the_refusal_carries_the_correction_and_nothing_runs():
    calls = []

    def handler(arguments, context):
        validate_workflow_steps(arguments["changes"]["steps"])
        calls.append(arguments)

    registry = ToolRegistry()
    registry.register(tool_definition("run_operation", "proposal", OperationRegistry().proposal_tool_schema(),
        handler))
    def genesis(predictors, **branch):
        return {"step_id": "fit", "operation_id": "model.genesis", "depends_on": ["square"],
                "spec": {"model_family": "ols", "branches": [{"branch_id": "main", "model_family": "ols", "outcome": "y",
                                       "predictors": predictors, **branch}]}}

    arguments = {"operation_id": "operation.multi_step", "target": {"run_id": "r", "node_ref": "stage:cleaned"},
                 "changes": {"steps": [FEATURE_SQUARE, genesis(["x", "x_sq"])]}}
    result = call_tool(registry, "c", "run_operation", arguments, session_id="s")
    assert not result.ok and not calls
    [detail] = result.error_details
    assert "polynomial model term" in detail["message"] and "Nothing ran" in detail["retry_hint"]
    assert detail["corrected_changes"]["steps"] == [
        {**genesis(["x"], polynomials=[{"column": "x", "degree": 2}]), "depends_on": []}]
    validate_workflow_steps(detail["corrected_changes"]["steps"])
