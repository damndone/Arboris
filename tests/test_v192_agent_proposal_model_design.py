import pytest

from workbench.agent.proposal_text import proposal_lines
from workbench.agent.turn_messages import proposal_summary
from workbench.agent.workflow_contracts import validate_workflow_steps


@pytest.mark.parametrize(("family", "fields", "predictors", "expected"), [
    ("sa_did", {"entity_col": "state", "time_col": "year", "cohort_col": "first_treated_year"}, [],
     "Estimate sa_did: outcome (entity: state, time: year, cohort: first_treated_year)"),
    ("iv_2sls", {"iv_endog": ["price"], "iv_instruments": ["distance", "tax"]}, ["age"],
     "Estimate iv_2sls: outcome on age (iv endog: price, iv instruments: distance, tax)"),
])
def test_proposal_card_and_reply_name_the_declared_design(family, fields, predictors, expected):
    steps = [{"step_id": "estimate", "operation_id": "model.genesis",
              "spec": {"model_family": family, **fields, "branches": [
                  {"branch_id": "fit", "outcome": "outcome", "predictors": predictors}]}}]
    validate_workflow_steps(steps)
    proposal = {"operation_id": "operation.multi_step", "changes": {"steps": steps}}
    assert proposal_lines(proposal)[0] == expected
    assert proposal_summary(proposal, "en").splitlines()[1] == "1. " + expected
