"""What the approval card says a step computes, before the person confirms it.

2026-12-28 live round: every new column read "Create one typed feature recipe child from the registered recipe
vocabulary", so the step that subtracted two columns and the step that added them could not be told apart.
"""
from __future__ import annotations

import re

import pandas as pd
import pytest

from workbench.agent.proposal_text import proposal_lines, step_sentence
from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS
from workbench.contracts.pack_families import P7_FAMILY_DECLARATIONS
from workbench.predictive_research.contracts import FeatureRecipeV1
from workbench.predictive_research.feature_recipe import apply_feature_recipe, feature_recipe_formula
from workbench.services.operation_presentation import operation_title


def _recipe(operation, inputs, parameters, output="new"):
    return {"recipe_id": "r", "recipe_operation_id": operation, "inputs": inputs, "output": output, "parameters": parameters}


@pytest.mark.parametrize("spec,sentence", [
    (_recipe("derived_variable", ["a", "b"], {"operator": "subtract"}), "Create new = a − b"),
    (_recipe("derived_variable", ["a", "b"], {"operator": "add"}), "Create new = a + b"),
    (_recipe("derived_variable", ["b", "a"], {"operator": "multiply"}), "Create new = b × a"),
    (_recipe("interaction", ["a", "b"], {"left": "a", "right": "b"}), "Create new = a × b"),
    (_recipe("ratio", ["a", "b"], {"numerator": "b", "denominator": "a", "zero_policy": "fail_closed"}), "Create new = b ÷ a"),
    (_recipe("log", ["a"], {"input": "a"}), "Create new = ln(a)"),
    (_recipe("log", ["a"], {"input": "a", "base": 10}), "Create new = log base 10 of a"),
    (_recipe("recode", ["a"], {"input": "a", "mapping": {"1": 0, "2": 1}}), "Create new = a recoded 1 → 0, 2 → 1"),
    (_recipe("recode", ["a"], {"input": "a", "mapping": {"1": 0}, "default": 9}),
     "Create new = a recoded 1 → 0, else, missing included → 9"),
])
def test_a_new_column_is_shown_with_its_formula(spec, sentence):
    assert step_sentence("data.feature_recipe", spec) == sentence
    chinese = step_sentence("data.feature_recipe", spec, zh=True)
    assert chinese.startswith("新建 new = ") and "请核对" not in chinese


def test_every_recipe_the_registry_accepts_has_a_formula():
    samples = {"derived_variable": {"operator": "add"}, "interaction": {"left": "a", "right": "b"}, "log": {"input": "a"},
               "ratio": {"numerator": "a", "denominator": "b"}, "recode": {"input": "a", "mapping": {"1": 2}}}
    assert set(samples) == set(FeatureRecipeV1.ALLOWED_OPERATIONS)
    assert all(feature_recipe_formula(name, ["a", "b"], parameters) for name, parameters in samples.items())


def test_a_long_recode_is_bounded_and_says_how_many_rules_it_has():
    text = step_sentence("data.feature_recipe", _recipe("recode", ["a"], {"input": "a", "mapping": {str(i): i for i in range(40)}}))
    assert "(40 rules)" in text and len(text) < 200


def test_labels_reach_the_formula():
    spec = _recipe("derived_variable", ["pay", "cost"], {"operator": "subtract"}, "profit")
    assert step_sentence("data.feature_recipe", spec, {"pay": "收入"}) == "Create profit = pay (收入) − cost"


def test_derived_numeric_columns_are_shown_with_their_formulas():
    spec = {"recipes": [{"operator": "natural_log", "input_columns": ["wage"], "output_name": "lwage"},
                        {"operator": "multiply", "input_columns": ["a", "b"], "output_name": "ab"}]}
    assert step_sentence("statistical.derive_numeric", spec) == "Create lwage = ln(wage); ab = a × b"


@pytest.mark.parametrize("spec", [{}, {"recipes": None}, {"inputs": "a", "parameters": [1]},
                                  _recipe("derived_variable", ["a"], {"operator": "add"}), _recipe("unknown", ["a"], {})])
def test_an_incomplete_recipe_falls_back_to_the_interface_name(spec):
    assert step_sentence("data.feature_recipe", spec).startswith("Create a feature")
    assert step_sentence("statistical.derive_numeric", spec).startswith("Derive a numeric column")


def test_a_pack_step_names_the_role_of_each_column_and_its_settings():
    spec = {"input_mode": "frame", "column_bindings": {"outcome": "score", "treatment": "visit", "covariates": ["x1", "x2"]},
            "options": {"estimand": "ATT", "method": "aipw", "support_policy": "internal_name_v1", "trim": None}}
    assert step_sentence("treatment_effects.estimate", spec) == (
        "Treatment effect: outcome = score; treatment = visit; covariates = x1, x2; estimand = ATT; method = aipw")


def test_no_step_sentence_shows_registry_wording():
    internal = re.compile(r"regist|vocabular|server|typed|model pack|recipe child", re.I)
    packs = {operation for family in P7_FAMILY_DECLARATIONS for operation in family.operation_ids}
    for operation in sorted(WORKFLOW_STEP_SPEC_CONTRACTS):
        spec = {"capability_ref": "tool", "operation": "fit"} if operation == "model.custom" else {}
        text = step_sentence(operation, spec)
        assert not internal.search(text), (operation, text)
        assert operation not in step_sentence(operation, spec, zh=True), operation
        if operation in packs:
            assert text == operation_title(operation), "a pack step is named by its own title, never by its family's"


def test_the_card_lists_subtraction_and_addition_apart():
    steps = [{"step_id": name, "operation_id": "data.feature_recipe",
              "spec": _recipe("derived_variable", ["dem", "rep"], {"operator": operator}, name)}
             for name, operator in (("gap", "subtract"), ("total", "add"))]
    assert proposal_lines({"operation_id": "operation.multi_step", "changes": {"steps": steps}}) == [
        "Create gap = dem − rep", "Create total = dem + rep"]


@pytest.mark.parametrize("operation,parameters", [
    ("derived_variable", {"operator": "subtract"}), ("derived_variable", {"operator": "add"}),
    ("interaction", {"left": "a", "right": "b"}), ("ratio", {"numerator": "a", "denominator": "b", "zero_policy": "fail_closed"}),
])
def test_the_formula_is_what_the_recipe_computes(operation, parameters):
    frame = pd.DataFrame({"a": [7.0, 2.0], "b": [4.0, 8.0]})
    recipe = FeatureRecipeV1("r", operation, 1, ("a", "b"), ("new",), ("numeric",), parameters, "stateless", "source")
    left, sign, right = feature_recipe_formula(operation, ["a", "b"], parameters).split(" ")
    expected = {"−": frame[left] - frame[right], "+": frame[left] + frame[right],
                "×": frame[left] * frame[right], "÷": frame[left] / frame[right]}[sign]
    assert apply_feature_recipe(frame, recipe)["new"].tolist() == expected.tolist()
