"""A column times itself is refused as a derived column with the model term that expresses it (2026-12-06).

In the dev18 cs_hetero task the Agent spent 18 of its 60 requests on data.feature_recipe and derive_numeric calls
that multiplied experience by itself; the refusals said only "inputs is too short" or "requires two inputs".
"""
import pytest

from workbench.agent.workflow_contract_parts.validation import _schema_leaf_mismatch, _validate_step_spec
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
