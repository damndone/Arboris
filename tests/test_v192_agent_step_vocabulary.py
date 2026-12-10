"""Audit 2026-12-10 R2/R3: one concept, one reading; options that carry no choice may be left out.

Rules checked over every registered step contract, so a new operation cannot reintroduce the defects:
an object field that accepts {} is never required, every field named like a level declares what kind of
level it is, and levels, concept synonyms and chained sources are read the same way by every caller.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import pytest

from workbench.agent import tools as tools_module
from workbench.agent.workflow_contract_parts.contracts import accepts_empty_object
from workbench.agent.workflow_contract_parts.graph import validate_workflow_steps
from workbench.agent.workflow_contract_parts.registry import WORKFLOW_STEP_SPEC_CONTRACTS
from workbench.agent.workflow_contract_parts.signature import published_step_signature
from workbench.agent.workflow_contract_parts.vocabulary import canonical_step_spec
from workbench.contracts.common.errors import OperationValidationError
from workbench.contracts.common.field_semantics import (
    CONCEPTS, LEVEL_KINDS, LEVEL_MARKER, LEVEL_NAMES, complement, level_kind,
)

LEVEL_LIKE = re.compile(r"^(alpha|level|confidence_level|significance_level|conf_level|ci_level)$|_alpha$")


def _fields(schema: Any, path: str):
    if not isinstance(schema, Mapping):
        return
    yield path, schema
    for name, item in (schema.get("properties") or {}).items():
        yield from _fields(item, f"{path}.{name}")
    if isinstance(schema.get("items"), Mapping):
        yield from _fields(schema["items"], f"{path}[]")


def _all_fields():
    for operation_id, contract in WORKFLOW_STEP_SPEC_CONTRACTS.items():
        for name in contract.fields:
            yield from ((operation_id, path, schema)
                        for path, schema in _fields(contract.field_schemas.get(name, {}), name))


def _noted(function, *args):
    notes: list[str] = []
    token = tools_module._TOOL_NOTES.set(notes)
    try:
        return function(*args), notes
    finally:
        tools_module._TOOL_NOTES.reset(token)


def test_no_required_object_field_accepts_an_empty_object():
    offending = sorted((operation_id, name) for operation_id, contract in WORKFLOW_STEP_SPEC_CONTRACTS.items()
                       for name in contract.required
                       if contract.field_types.get(name) == "object"
                       and accepts_empty_object(contract.field_schemas.get(name)))
    assert offending == []
    defaulted = {operation_id for operation_id, contract in WORKFLOW_STEP_SPEC_CONTRACTS.items()
                 if "options" in contract.field_defaults}
    assert len(defaulted) >= 68 and "test.chi_square" in defaulted


def test_a_defaulted_field_is_published_optional_with_its_default():
    contract = WORKFLOW_STEP_SPEC_CONTRACTS["test.chi_square"]
    payload, schema = contract.to_payload(), contract.to_schema()
    assert "options" not in payload["required"] and "options" in payload["optional"]
    assert payload["field_defaults"] == {"options": {}}
    assert "options" not in schema["required"] and schema["properties"]["options"]["default"] == {}
    assert "options?: {" in published_step_signature("test.chi_square")


def test_an_object_that_needs_a_key_stays_required():
    assert "mapping" in WORKFLOW_STEP_SPEC_CONTRACTS["data.rename"].required
    assert "terms" in WORKFLOW_STEP_SPEC_CONTRACTS["postestimation.lincom"].required
    assert "options" in WORKFLOW_STEP_SPEC_CONTRACTS["resampling.bootstrap"].required


def test_every_level_named_field_declares_its_kind():
    unmarked = sorted(f"{operation_id}:{path}" for operation_id, path, schema in _all_fields()
                      if LEVEL_LIKE.search(path.rsplit(".", 1)[-1]) and schema.get(LEVEL_MARKER) not in LEVEL_KINDS)
    assert unmarked == []


def test_alpha_as_a_model_parameter_is_never_a_level():
    kinds = {(operation_id, path): schema.get(LEVEL_MARKER) for operation_id, path, schema in _all_fields()}
    for operation_id in ("prediction.native_ridge", "prediction.native_elastic_net", "time_series.ets_trend",
                         "time_series.holt_winters_additive"):
        assert kinds[(operation_id, "options.alpha")] == "parameter"
    assert kinds[("nonparametric.mann_whitney", "options.alpha")] == "significance"
    assert kinds[("survival.kaplan_meier", "options.confidence_level")] == "confidence"
    assert kinds[("postestimation.lincom", "level")] == "confidence"


@pytest.mark.parametrize("confidence", [0.95, 0.9, 0.99])
def test_an_alpha_alias_is_the_native_value_bit_for_bit(confidence):
    native = {0.95: 0.05, 0.9: 0.1, 0.99: 0.01}[confidence]
    assert complement(confidence).hex() == native.hex()
    assert complement(native).hex() == confidence.hex()
    spec = {"input_mode": "typed", "column_bindings": {"x": "a", "y": "b"}, "options": {"confidence_level": confidence}}
    renamed, notes = _noted(canonical_step_spec, "nonparametric.mann_whitney", spec, "s")
    assert renamed["options"] == {"alpha": native} and type(renamed["options"]["alpha"]) is float
    assert renamed["options"]["alpha"].hex() == native.hex()
    assert notes == [f"step s: in nonparametric.mann_whitney, options.confidence_level={confidence} is "
                     f"options.alpha={native} (1 - {confidence}); used as that."]


def test_a_confidence_level_written_as_alpha_is_converted_into_the_declared_field():
    spec = {"input_mode": "frame", "column_bindings": {"duration": "t", "event": "d"}, "options": {"alpha": 0.05}}
    renamed, notes = _noted(canonical_step_spec, "survival.kaplan_meier", spec, "km")
    assert renamed["options"] == {"confidence_level": 0.95}
    assert "options.alpha=0.05 is options.confidence_level=0.95" in notes[0]


def test_a_level_of_the_same_kind_is_renamed_without_conversion():
    renamed, _ = _noted(canonical_step_spec, "postestimation.lincom", {"model_ref": "m", "terms": {"x": 1},
                                                                       "confidence_level": 0.9}, "l")
    assert renamed == {"model_ref": "m", "terms": {"x": 1}, "level": 0.9}


def test_an_alias_whose_value_is_the_other_kind_is_refused_with_both_readings():
    spec = {"input_mode": "frame", "column_bindings": {"duration": "t", "event": "d"}, "options": {"alpha": 0.95}}
    with pytest.raises(OperationValidationError, match=r"options\.alpha=0\.95 looks like a confidence level; "
                                                        r"alpha is a significance level, 1 - confidence: 0\.05"):
        canonical_step_spec("survival.kaplan_meier", spec, "km")


@pytest.mark.parametrize("operation_id,spec", [
    ("time_series.holt_winters_fit_alpha", {"options": {"alpha": 0.3}}),
    ("prediction.native_ridge", {"options": {"confidence_level": 0.95}}),
    ("nonparametric.mann_whitney", {"options": {"alpha": 0.05, "confidence_level": 0.95}}),
    ("nonparametric.mann_whitney", {"options": {"confidence_level": "0.95"}}),
])
def test_an_alias_with_no_single_reading_is_left_for_validation(operation_id, spec):
    assert canonical_step_spec(operation_id, spec, "s") == spec


@pytest.mark.parametrize("operation_id,options,message", [
    ("nonparametric.mann_whitney", {"alpha": 0.95}, r"options\.alpha=0\.95 looks like a confidence level.*: 0\.05"),
    ("survival.kaplan_meier", {"confidence_level": 0.05},
     r"options\.confidence_level=0\.05 looks like a significance level.*: 0\.95"),
    ("survival.kaplan_meier", {"confidence_level": 95}, r"strictly between 0 and 1, not 95"),
])
def test_a_declared_level_in_the_wrong_half_is_refused_with_the_value_meant(operation_id, options, message):
    contract = WORKFLOW_STEP_SPEC_CONTRACTS[operation_id]
    bindings = {"x": "a", "y": "b"} if "x" in contract.field_schemas["column_bindings"]["properties"] else {
        "duration": "a", "event": "b"}
    step = {"step_id": "s", "operation_id": operation_id,
            "spec": {"input_mode": contract.field_enums["input_mode"][0], "column_bindings": bindings,
                     "options": options}}
    with pytest.raises(OperationValidationError, match=message):
        validate_workflow_steps([step], available_columns=["a", "b"])


def test_a_parameter_named_alpha_is_never_range_checked():
    contract = WORKFLOW_STEP_SPEC_CONTRACTS["time_series.holt_winters_additive"]
    schema = contract.field_schemas["options"]["properties"]["alpha"]
    assert level_kind(schema) is None


def test_the_concept_vocabularies_do_not_overlap():
    written = [name for concept in CONCEPTS.values() for name in concept.written]
    levels = [name for names in LEVEL_NAMES.values() for name in names]
    assert len(written + levels) == len(set(written + levels))
    assert all(concept.declared <= concept.written for concept in CONCEPTS.values())


@pytest.mark.parametrize("operation_id,spec,expected", [
    ("statistical.explore", {"operation": "summarize", "columns": ["a"]},
     {"operation": "summarize", "selected_columns": ["a"]}),
    ("nonparametric.kruskal_wallis", {"column_bindings": {"group_column": "g", "value": "v"}},
     {"column_bindings": {"value": "v", "group": "g"}}),
    ("diagnostics.white", {"column_bindings": {"y": "a", "design": ["b"]}},
     {"column_bindings": {"design": ["b"], "response": "a"}}),
    ("data.tsset", {"time": "year", "frequency": "Y"}, {"frequency": "Y", "time_column": "year"}),
])
def test_a_concept_synonym_is_renamed_to_the_one_declared_field(operation_id, spec, expected):
    renamed, notes = _noted(canonical_step_spec, operation_id, spec, "s")
    assert renamed == expected and len(notes) == 1 and "used as that" in notes[0]


@pytest.mark.parametrize("operation_id,spec", [
    ("nonparametric.mann_whitney", {"column_bindings": {"x": "a", "outcome": "b"}}),
    ("nonparametric.kruskal_wallis", {"column_bindings": {"group_column": "g", "grouping": "h", "value": "v"}}),
    ("nonparametric.kruskal_wallis", {"column_bindings": {"group": "g", "group_column": "h", "value": "v"}}),
    ("statistical.explore", {"operation": "summarize", "columns": "a"}),
    ("network.centrality", {"column_bindings": {"outcome": "a"}}),
])
def test_a_synonym_with_no_single_reading_is_left_for_validation(operation_id, spec):
    assert canonical_step_spec(operation_id, spec, "s") == spec


def test_omitted_options_and_empty_options_compile_to_the_same_plan():
    from workbench.agent.workflow import compile_workflow

    def compiled(spec):
        return compile_workflow(
            workflow_id="w", target={"run_id": "r", "node_ref": "stage:cleaned", "artifact_id": "a"},
            preconditions={"context_fingerprint": "f"},
            steps=[{"step_id": "s", "operation_id": "test.chi_square", "spec": spec}], available_columns=["a", "b"])

    with_options = compiled({"input_mode": "frame", "column_bindings": {"columns": ["a", "b"]}, "options": {}})
    without = compiled({"column_bindings": {"columns": ["a", "b"]}})
    assert without.plan_fingerprint == with_options.plan_fingerprint
    assert [step.to_dict() for step in without.steps] == [step.to_dict() for step in with_options.steps]
    assert without.steps[0].spec["options"] == {}


def _recipe(step_id, inputs, output, depends_on=(), operation="derived_variable", parameters=None):
    return {"step_id": step_id, "operation_id": "data.feature_recipe", "depends_on": list(depends_on),
            "spec": {"inputs": inputs, "output": output, "output_type": "numeric", "recipe_id": output,
                     "recipe_operation_id": operation, "parameters": parameters or {"operator": "add"}}}


def test_a_step_on_a_chain_of_producers_reads_the_last_one():
    """qrdata 390 (panels of 2026-12-09/10): vote_share_diff depended on vote_diff and total_votes, a chain."""

    steps = [_recipe("total", ["d", "r"], "total_votes"),
             _recipe("diff", ["d", "r"], "vote_diff", ["total"], parameters={"operator": "subtract"}),
             _recipe("share", ["vote_diff", "total_votes"], "share", ["diff", "total"], "ratio",
                     {"numerator": "vote_diff", "denominator": "total_votes", "zero_policy": "fail_closed"})]
    ordered, notes = _noted(lambda: validate_workflow_steps(steps, available_columns=["d", "r"]))
    sources = {step["step_id"]: step["spec"].get("source") for step in ordered}
    assert sources == {"total": None, "diff": {"from_step": "total", "output": "produced_dataset"},
                       "share": {"from_step": "diff", "output": "produced_dataset"}}
    assert any("form one chain ending in diff" in note for note in notes)


def test_independent_producers_are_still_refused():
    steps = [_recipe("total", ["d", "r"], "total_votes"),
             _recipe("diff", ["d", "r"], "vote_diff", parameters={"operator": "subtract"}),
             _recipe("share", ["vote_diff", "total_votes"], "share", ["diff", "total"], "ratio",
                     {"numerator": "vote_diff", "denominator": "total_votes", "zero_policy": "fail_closed"})]
    with pytest.raises(OperationValidationError, match="does not declare a source"):
        validate_workflow_steps(steps, available_columns=["d", "r"])


def test_a_producer_outside_the_chain_is_still_refused():
    steps = [_recipe("total", ["d", "r"], "total_votes"),
             _recipe("other", ["d", "r"], "other"),
             _recipe("diff", ["d", "r"], "vote_diff", ["total"], parameters={"operator": "subtract"}),
             {"step_id": "fit", "operation_id": "statistical.explore", "depends_on": ["diff", "total", "other"],
              "spec": {"operation": "summarize", "selected_columns": ["vote_diff"]}}]
    with pytest.raises(OperationValidationError, match="does not declare a source"):
        validate_workflow_steps(steps, available_columns=["d", "r"])


def test_the_agent_normalizes_with_the_same_vocabulary():
    from workbench.agent.operations import _normalize_steps

    arguments = {"operation_id": "operation.multi_step", "changes": {"steps": [{
        "step_id": "km", "operation_id": "survival.kaplan_meier",
        "spec": {"column_bindings": {"duration": "t", "event": "d"}, "alpha": 0.1}}]}}
    result, notes = _noted(_normalize_steps, arguments)
    spec = result["changes"]["steps"][0]["spec"]
    assert spec == {"column_bindings": {"duration": "t", "event": "d"}, "input_mode": "frame",
                    "options": {"confidence_level": 0.9}}
    assert any("alpha=0.1 is options.confidence_level=0.9" in note for note in notes)
