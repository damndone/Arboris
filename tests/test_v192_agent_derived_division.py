"""A division written as derived_variable is pointed to the ratio recipe, which already divides (2026-12-10).

Panel qr55-ask-4310b89d-20261210, qrdata.380: derived_variable with numerator/denominator, then operator "divide";
the refusals listed add, subtract, multiply and never named ratio, which the GUI's divide already uses. The task
was answered wrong.
"""
import json

import pandas as pd
import pytest

from workbench.agent.workflow_contract_parts.validation import _validate_step_spec
from workbench.contracts.common.errors import OperationValidationError

RATIO = json.dumps({"numerator": "fullafter", "denominator": "staff", "zero_policy": "fail_closed"})


def recipe(operation, parameters, inputs=("fullafter", "staff")):
    return {"inputs": list(inputs), "output": "share", "parameters": parameters, "recipe_id": "share",
            "recipe_operation_id": operation}


@pytest.mark.parametrize("parameters", [
    {"operator": "divide"}, {"operator": "/"}, {"operator": "Ratio"},
    {"operator": "divide", "numerator": "fullafter", "denominator": "staff"},
    {"numerator": "fullafter", "denominator": "staff"},
])
def test_a_division_as_derived_variable_names_the_ratio_recipe(parameters):
    with pytest.raises(OperationValidationError) as refused:
        _validate_step_spec("data.feature_recipe", recipe("derived_variable", parameters))
    assert f"recipe_operation_id ratio with parameters {RATIO}" in str(refused.value)


@pytest.mark.parametrize("parameters", [{"operator": "power"}, {"left": "fullafter", "right": "staff"}])
def test_other_refusals_do_not_mention_ratio(parameters):
    with pytest.raises(OperationValidationError) as refused:
        _validate_step_spec("data.feature_recipe", recipe("derived_variable", parameters))
    assert "ratio" not in str(refused.value)


def _ratio_recipe():
    from workbench.predictive_research.contracts import FeatureRecipeV1

    return FeatureRecipeV1(recipe_id="share", operation_id="ratio", operation_version=1,
                           inputs=("fullafter", "staff"), outputs=("share",), output_types=("numeric",),
                           parameters=json.loads(RATIO), fit_scope="stateless", source_artifact="source")


def test_the_suggested_ratio_step_is_accepted_and_divides():
    from workbench.predictive_research.feature_recipe import apply_feature_recipe

    _validate_step_spec("data.feature_recipe", recipe("ratio", json.loads(RATIO)))
    frame = pd.DataFrame({"fullafter": [3.0, 5.0], "staff": [6.0, 10.0]})
    assert apply_feature_recipe(frame, _ratio_recipe())["share"].tolist() == [0.5, 0.5]


def test_the_ratio_recipe_still_refuses_a_zero_denominator():
    from workbench.predictive_research.contracts import ContractError
    from workbench.predictive_research.feature_recipe import apply_feature_recipe

    frame = pd.DataFrame({"fullafter": [3.0, 5.0], "staff": [6.0, 0.0]})
    with pytest.raises(ContractError, match="zero or missing"):
        apply_feature_recipe(frame, _ratio_recipe())


def test_the_operator_schema_says_where_division_is():
    from workbench.agent.workflow_contract_parts.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    branches = WORKFLOW_STEP_SPEC_CONTRACTS["data.feature_recipe"].spec_branches
    derived = next(b for b in branches if b["properties"]["recipe_operation_id"]["const"] == "derived_variable")
    assert "ratio" in derived["properties"]["parameters"]["properties"]["operator"]["description"]
