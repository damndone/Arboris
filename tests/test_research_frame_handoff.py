"""A derived input must survive review, rejection and explicit source repair."""

import pandas as pd
import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool
from tests.test_v192_agent_chain_two_period import confirm, design_fixture


def test_recipe_inputs_wait_for_materialization_without_losing_source_types(tmp_path, monkeypatch):
    from tests.test_research_orchestration import compose, goal
    from workbench.contracts.common.errors import OperationValidationError
    from workbench.research_intents import compile_intent

    frame = pd.DataFrame({"amount": range(1, 41), "height": [45, 55, 65, 63, 62] * 8, "other": range(40)})
    derive = goal("statistical.derive_numeric", recipes=[
        {"operator": "natural_log", "input_columns": ["amount"], "output_name": "logged"}])
    explore = {**goal("statistical.explore", operation="summarize_detail", selected_columns=["logged"]), "from": [1]}
    model = goal("model.ols", outcome="height", predictors=["logged"])
    intent = compose(derive, explore, {**model, "from": [2]})
    _, research, types = compile_intent(intent, {}, frame)
    assert research["input_checks"][-1] == {
        "step_id": "goal3", "status": "deferred", "code": "UPSTREAM_SOURCE_PENDING"}
    assert types == {name: str(frame[name].dtype) for name in ("height", "amount")}
    assert compile_intent(compose(derive, {**model, "from": [1]}), {}, frame)[2] == types
    for bad in (compose(derive, model), compose(derive, explore, {
            **goal("model.ols", outcome="height", predictors=["misspelled"]), "from": [2]})):
        with pytest.raises(OperationValidationError, match="missing column"):
            compile_intent(bad, {}, frame)
    case = design_fixture(tmp_path, monkeypatch, frame)
    proposal = _execute_tool(case, "run_operation", {
        "intent": intent, "source": {"run_id": case.run_id, "node_ref": "stage:source"}})
    assert proposal.ok and proposal.output["requires_confirmation"], proposal
    done = confirm(case, proposal)
    assert done.status == "completed", done.error
    fitted = case.orchestrator.context_provider.executed_workflow_results(done)[-1]
    result, = fitted["model_estimates"]["models"]
    assert result["nobs"] == len(frame) and any(row["term"] == "logged" for row in result["coefficients"])


def test_pack_proposal_validates_the_materialized_recipe_on_both_routes(tmp_path, monkeypatch):
    from tests.test_p7_adoption_calls import _synthetic_control_case
    from tests.test_research_orchestration import compose, goal
    from workbench.research_intents import compile_intent

    wide, options = _synthetic_control_case()
    frame = wide.assign(period=options.pop("periods")).melt(id_vars="period", var_name="unit", value_name="value")
    frame["volume"] = frame["value"].abs() + 1
    options.update(unit_column="unit", time_column="period")
    derive = goal("statistical.derive_numeric", recipes=[
        {"operator": "natural_log", "input_columns": ["volume"], "output_name": "logged"}])
    explore = {**goal("statistical.explore", operation="summarize_detail", selected_columns=["logged"]), "from": [1]}
    estimate = {**goal("synthetic_control.fit", outcomes=["logged"], options=options), "from": [2]}
    intent = compose(derive, explore, estimate)
    steps, research, _ = compile_intent(intent, {}, frame)
    assert research["input_checks"][-1]["code"] == "UPSTREAM_SOURCE_PENDING"
    case = design_fixture(tmp_path, monkeypatch, frame)
    for args in (_arguments(case, steps), {"intent": intent, "source": {
            "run_id": case.run_id, "node_ref": "stage:source"}}):
        proposal = _execute_tool(case, "run_operation", args)
        assert proposal.ok and proposal.output["requires_confirmation"], (
            "Defer checks on a declared recipe until the pack receives the computed column", proposal)
    done = confirm(case, proposal)
    assert done.status == "completed", done.error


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


def test_empty_adjustment_roles_explain_the_requested_model_route_without_changing_methods():
    from workbench.agent.workflow_contracts import validate_workflow_steps
    from workbench.contracts.common.errors import OperationValidationError
    from workbench.research_intents import compile_intent
    from workbench.research_orchestration import compose_roles

    method = "treatment_effects.estimate"
    declarations = compose_roles([method, "matching.att", "iv.gmm"])
    for name in (method, "matching.att"):
        assert declarations[name]["minimum_items"]["covariates"] == 1
    assert declarations["iv.gmm"]["minimum_items"]["instruments"] == 1
    frame = pd.DataFrame({"price": [1, 2, 3, 4], "coupon": [1, 0, 0, 1]})
    roles = {"outcome": "price", "treatment": "coupon", "covariates": []}
    options = {"method": "ra", "estimand": "ATE"}
    direct = {"step_id": "effect", "operation_id": method, "spec": {
        "column_bindings": roles, "input_mode": "frame", "options": options}}
    with pytest.raises(OperationValidationError, match="unadjusted regression"):
        validate_workflow_steps([direct], available_columns=list(frame))
    for intent in ({"design": "treatment_effect", **roles, **options},
                   {"design": "compose", "goals": [{"capability": method, "bindings": dict(roles, options=options)}]}):
        with pytest.raises(OperationValidationError, match="unadjusted regression"):
            compile_intent(intent, {}, frame)


def test_one_proposal_keeps_the_requested_unadjusted_model_on_the_derived_frame(tmp_path, monkeypatch):
    case = design_fixture(tmp_path, monkeypatch, pd.DataFrame({
        "eligible": [True] * 40 + [False] * 20, "coupon": [1, 0, 0, 1] * 15,
        "price": [4, 9, 7, 6] * 10 + [40, 11, 9, 42] * 5}))
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"},
            "intent": {"design": "compose", "goals": [
                {"capability": "data.subset", "bindings": {
                    "filters": [{"column": "eligible", "op": "eq", "value": True}]}},
                {"capability": "model.ols", "from": [1],
                 "bindings": {"outcome": "price", "predictors": ["coupon"]}}]}}
    result = _execute_tool(case, "run_operation", args)
    assert result.ok and result.output["requires_confirmation"], result
    done = confirm(case, result)
    assert done.status == "completed", done.error
    _, fitted = case.orchestrator.context_provider.executed_workflow_results(done)
    model, = fitted["model_estimates"]["models"]
    term, = [x for x in model["coefficients"] if x["term"] == "coupon"]
    assert model["nobs"] == 40 and term["estimate"] == pytest.approx(-3)
