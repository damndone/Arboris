"""A derived input must survive review, rejection and explicit source repair."""

import pandas as pd
import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool
from tests.test_v192_agent_chain_two_period import confirm, design_fixture


def test_explicit_source_repair_fits_only_the_confirmed_rows(tmp_path, monkeypatch):
    sample = pd.DataFrame({"active": [1] * 40 + [0] * 20, "arm": [0, 1] * 30,
                           "score": [1, 5, 3, 7] * 10 + [50, 2] * 10})
    case = design_fixture(tmp_path, monkeypatch, sample)
    subset = {"step_id": "eligible", "operation_id": "data.subset",
              "spec": {"filters": [{"column": "active", "op": "eq", "value": 1}]}}
    created = _execute_tool(case, "run_operation", _arguments(case, [subset]))
    assert created.ok and created.output["requires_confirmation"], created
    produced = confirm(case, created)
    assert produced.status == "completed", produced.error
    binding = produced.outputs["workflow_state"]["steps"]["eligible"]["produced_dataset"]
    analysis = {"step_id": "contrast", "operation_id": "model.genesis", "depends_on": ["eligible"],
                "spec": {"model_family": "ols", "branches": [
                    {"branch_id": "difference", "model_family": "ols", "outcome": "score", "predictors": ["arm"]}]}}
    prior = _arguments(case, [analysis])
    incorrect = _execute_tool(case, "run_operation", dict(prior, prepare_only=True))
    assert not incorrect.ok, "Never prepare the original frame when the only declared dependency produced a subtable"
    receipt, = case.orchestrator.context_provider.executed_workflow_results(produced)
    source = receipt["input_for_next_step"]["spec.source"]
    assert source == {"from_step": "eligible", "output": "produced_dataset"}
    repaired = dict(analysis, spec={**analysis["spec"], "source": source})
    proposal = _execute_tool(case, "run_operation", _arguments(case, [repaired]))
    assert proposal.ok and proposal.output["requires_confirmation"], proposal
    assert proposal.output["proposal"]["target"]["node_ref"] == binding["node_ref"]
    done = confirm(case, proposal)
    assert done.status == "completed", done.error
    evidence = case.orchestrator.context_provider.executed_workflow_results(done)[0]
    model, = evidence["model_estimates"]["models"]
    assert model["nobs"] == 40
    term, = [row for row in model["coefficients"] if row["term"] == "arm"]
    assert abs(term["estimate"] - 4) < 1e-12
    assert "from_step" in str(incorrect.error_details), "Give the exact source repair on a rejected data dependency"


@pytest.mark.parametrize("consumer,fields", [
    ("data.aggregate", {"output": "model_result"}),
    ("data.aggregate", {"output": "produced_dataset", "other": "sample"}),
    ("unregistered", {"output": "produced_dataset"}),
])
def test_never_discard_an_unverified_source(consumer, fields):
    from workbench.agent.validation_followups import reading_completed_output

    step = {"step_id": "summary", "operation_id": consumer, "spec": {"source": {"from_step": "trim", **fields}}}
    request = {"operation_id": "operation.multi_step", "changes": {"steps": [step]},
               "target": {"run_id": "run", "node_ref": "raw"}}
    assert reading_completed_output(request, lambda: {"trim": {("run", "sample")}}) is request
