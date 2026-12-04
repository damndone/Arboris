"""Conditional treatment-design discovery through the outbound panel advice."""
import json

import pytest

from tests.test_v192_advisor_design import panel
from workbench.agent.prefetch_design import project_guarded_prefetch
from workbench.agent.workflow_contracts import validate_model_genesis_spec
from workbench.contracts.model.family import DID_MODE_VALUES
from workbench.design_advisor import advise_design, assess_method_choice


def outbound(data):
    data["schema"] = "workbench.initial_plan_facts.v1"
    context = {"observations": data, "protocol_version": "initial-plan-facts/v1"}
    message = {"role": "system", "name": "workbench_initial_plan", "content": json.dumps({"context": context})}
    return json.loads(project_guarded_prefetch(message)["content"])["context"]["observations"]["design_advice"]


def test_panel_discovery_exposes_alternative_valid_inputs_without_binding_roles():
    data = panel()
    data["dataset"]["columns"] = [column for column in data["dataset"]["columns"]
                                  if column["name"] not in ("exposed", "after")]
    data["dataset"]["column_count"] = len(data["dataset"]["columns"])
    advice = outbound(data)
    assert [item["family"] for item in advice["candidates"]] == ["panel_ols"]
    assert advice["needs_confirmation"] == []
    data["design"]["requested_family"] = "did"
    advice = outbound(data)
    assert advice["candidates"] == []
    text = json.dumps(advice)
    modes = {"cohort": {"did_cohort_col": "cohort"}, "two_by_two": {"did_treat_col": "g", "did_post_col": "p"},
             "status": {"did_status_col": "d"}}
    assert set(modes) == set(DID_MODE_VALUES)
    for mode, fields in modes.items():
        assert f"did_mode={mode}" in text and all(field in text for field in fields)
        spec = {"model_family": "did", "did_mode": mode, "entity_col": "company", "time_col": "period",
                "branches": [{"branch_id": "estimate", "outcome": "target", "predictors": []}], **fields}
        assert validate_model_genesis_spec(spec).family == "did"
    assert "benchmark" in text and "absorbing" in text
    assert "did_cohort_col" not in advise_design(data)["basis"]


def test_staggered_cohort_keeps_primary_estimators_and_allows_explained_twfe_comparison():
    data = panel(treatment_timing="staggered", did_cohort_col="cohort")
    advice = outbound(data)
    assert [item["family"] for item in advice["candidates"]] == ["cs_did", "sa_did"]
    text = json.dumps(advice)
    for phrase in ("cohort_col", "did_cohort_col", "did_mode", "benchmark", "heterogeneous", "Bacon"):
        assert phrase in text
    signed = advise_design(data)
    with pytest.raises(ValueError, match="Explain why"):
        assess_method_choice(signed, "did")
    assert assess_method_choice(signed, "did", reason="Requested TWFE benchmark")["status"] == "override"


def test_switching_status_cannot_be_promoted_to_absorbing_twfe():
    advice = outbound(panel(treatment_timing="switching", did_status_col="exposed"))
    assert [item["family"] for item in advice["candidates"]] == ["dcdh"]
    assert "TWFE" not in json.dumps(advice)

@pytest.mark.parametrize(("measurement", "expected"), [
    ("continuous", ["panel_ols"]), ("count", ["poisson", "negative_binomial"]),
])
def test_company_productivity_panel_has_no_adoption_prompt(measurement, expected):
    from tests.test_v192_advisor_design import facts

    data = facts(measurement, columns=("firm", "quarter", "investment"), structure="panel")
    data["panel"] = {"entity_col": "firm", "time_col": "quarter"}
    advice = outbound(data)
    assert [item["family"] for item in advice["candidates"]] == expected
    assert "did_mode" not in json.dumps(advice)
    assert all("treatment" not in line for line in advice["needs_confirmation"])
