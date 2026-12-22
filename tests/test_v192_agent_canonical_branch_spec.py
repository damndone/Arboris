"""Plan verification rebuilds a fit's recorded specification with the function the runtime records it with.

exp-lane-80b22207 collinear.open.1 (2026-12-08): the approved declaration and the executed step were the
same, but verification compared field by field against the recorded form, so a field the recorded form
spells differently (an empty mapping it omits) blocked delivery to the 60-request cap.
"""
import pytest

from workbench.research_specifications import FROZEN_BRANCH_FIELDS, FROZEN_STEP_FIELDS, frozen_branch_spec, recorded_fields
from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS, model_family_contract
from tests.test_v192_agent_empty_model_options import empty_options_fit  # noqa: F401

OLS = model_family_contract("ols")


@pytest.mark.parametrize("left,right", [
    ({"model_family": "ols", "model_options": {}}, {"model_family": "ols"}),
    ({"model_family": "ols", "covariance": OLS.default_covariance}, {"model_family": "ols"}),
])
def test_two_spellings_of_one_fit_freeze_alike(left, right):
    branch = {"branch_id": "main", "outcome": "y", "predictors": ["x"]}
    assert frozen_branch_spec(left, branch, OLS) == frozen_branch_spec(right, branch, OLS)


@pytest.mark.parametrize("change", [
    {"covariance": "robust"}, {"model_options": {"alpha": 0.1}}, {"by_group": "region"},
])
def test_a_setting_that_changes_the_fit_changes_the_frozen_form(change):
    branch = {"branch_id": "main", "outcome": "y", "predictors": ["x"]}
    base = {"model_family": "ols"}
    assert frozen_branch_spec({**base, **change}, branch, OLS) != frozen_branch_spec(base, branch, OLS)


def test_branch_settings_override_step_settings():
    frozen = frozen_branch_spec({"model_family": "ols", "covariance": "robust"},
                                {"outcome": "y", "predictors": ["x"], "covariance": "clustered"}, OLS)
    assert frozen["covariance"] == "clustered"


@pytest.mark.parametrize("family", sorted(MODEL_FAMILY_CONTRACTS))
def test_every_family_records_its_context_fields(family):
    contract = model_family_contract(family)
    step_fields, branch_fields = recorded_fields(contract)
    assert set(contract.context_spec_fields) <= step_fields and FROZEN_STEP_FIELDS <= step_fields
    assert branch_fields == FROZEN_BRANCH_FIELDS
    spec = {"model_family": family, **{name: f"{name}_column" for name in contract.context_spec_fields}}
    frozen = frozen_branch_spec(spec, {"outcome": "y", "predictors": ["x"]}, contract)
    assert set(frozen) <= step_fields | branch_fields


def test_an_unknown_family_is_a_changed_specification():
    from workbench.agent.plan_criteria import _declared_freeze, _recorded

    with pytest.raises(ValueError, match="model_scientific_spec_changed"):
        _recorded({"model_family": "not_a_family"})
    with pytest.raises(ValueError, match="model_scientific_spec_changed"):
        _declared_freeze({"model_family": "not_a_family"}, {"outcome": "y", "predictors": ["x"]})
    with pytest.raises(ValueError, match="model_scientific_spec_changed"):
        _declared_freeze({"model_family": "ols"}, {"outcome": "y"})


def test_the_runtime_records_the_shared_form(empty_options_fit):  # noqa: F811
    _, record, _ = empty_options_fit
    for step in record.changes["steps"]:
        frozen = record.outputs["workflow_state"]["steps"][step["step_id"]]["model_branches"][0]["branch_spec"]
        assert frozen == frozen_branch_spec(step["spec"], step["spec"]["branches"][0], OLS)
