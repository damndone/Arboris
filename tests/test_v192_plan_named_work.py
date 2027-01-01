"""A draft plan shows the work that ran for its steps, whichever card first offered them.

Live B1 (2026-12-27): HC3 could not be computed, the person confirmed the refit with robust errors, and the answer was
right, but the plan still read "failed, 0/1 completed step". A declined or edited card left its step pending in the same
way. A plan that was approved keeps its binding: other settings are not the work that was approved.
"""
import numpy as np
import pandas as pd
import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool
from tests.test_v192_agent_chain_two_period import confirm, design_fixture
from tests.test_v192_agent_completion_plan_obligations import SESSION, step
from tests.test_v192_plan_recorded_work import save
from workbench.agent.plans import approve, awaits_approval


@pytest.fixture
def case(tmp_path, monkeypatch):
    noise = np.random.default_rng(7)
    frame = pd.DataFrame({"dose": np.arange(60) % 5, "team": ["a", "b"] * 29 + ["a", "solo"]})
    frame["score"] = 3 + 0.4 * frame.dose + noise.normal(size=60)
    frame["weight"] = 60 + noise.normal(size=60)
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.execution_mode = "ask"
    case.repository.append(SESSION, "message", {"role": "user", "content": "Regress score on dose and team."})
    return case


def fit(step_id, covariance=None, *, outcome="score", predictors=("dose", "team")):
    settings = {"outcome": outcome, "predictors": list(predictors), **({"covariance": covariance} if covariance else {})}
    return {"step_id": step_id, "operation_id": "model.ols", "spec": settings}


def plan_of(case, *step_ids):
    save(case, [step(step_id, "model.ols", "Table") for step_id in step_ids])


def offer(case, *fits):
    return _execute_tool(case, "run_operation", _arguments(case, list(fits)))


def run(case, card):
    record = confirm(case, card)
    case.orchestrator.plan_store.apply_receipt(SESSION, record)
    return record


def statuses(case):
    return {item.step_id: item.status for item in case.orchestrator.plan_store.current(SESSION).steps}


def fail(case, card):
    assert run(case, card).status == "failed"


def decline(case, card):
    case.orchestrator.decline_proposal(card.output["proposal"]["proposal_id"], actor_type="user", reason="Use robust errors")


def leave(case, card):
    assert card.output["proposal"]["status"] == "pending"


@pytest.mark.parametrize("end_first_card", [fail, decline, leave])
def test_the_card_that_ran_finishes_the_step_it_names(case, end_first_card):
    plan_of(case, "fit")
    end_first_card(case, offer(case, fit("fit")))
    second = offer(case, fit("fit", "robust"))
    record = run(case, second)
    plan = case.orchestrator.plan_store.current(SESSION)
    assert record.status == "completed" and statuses(case) == {"fit": "done"} and not awaits_approval(plan)
    assert plan.steps[0].proposal_ref.proposal_id == second.output["proposal"]["proposal_id"]
    assert case.orchestrator.plan_store.apply_receipt(SESSION, record)[1] == []
    kept = [row.steps[0].status for row in case.orchestrator.plan_store.history(SESSION)]
    assert ("failed" in kept) == (end_first_card is fail)


def test_an_edited_card_finishes_its_step(case):
    plan_of(case, "fit")
    card = offer(case, fit("fit"))
    offered = card.output["proposal"]
    [work] = offered["changes"]["steps"]
    card.output["proposal"] = case.orchestrator.revise_proposal(offered["proposal_id"], base_revision=offered["revision"],
        changes={"steps": [{**work, "spec": {**work["spec"], "covariance": "robust"}}]}).to_dict()
    assert run(case, card).status == "completed" and statuses(case) == {"fit": "done"}


def test_a_failed_workflow_run_again_finishes_every_step_it_names(case):
    plan_of(case, "short", "full")
    fail(case, offer(case, fit("short", predictors=["dose"]), fit("full")))
    assert statuses(case) == {"short": "failed", "full": "failed"}
    run(case, offer(case, fit("short", "robust", predictors=["dose"]), fit("full", "robust")))
    assert statuses(case) == {"short": "done", "full": "done"}


@pytest.mark.parametrize("other", [fit("another", "robust"), fit("fit", "robust", outcome="weight")],
                         ids=["another-name", "another-outcome"])
def test_other_work_does_not_finish_a_failed_step(case, other):
    plan_of(case, "fit")
    fail(case, offer(case, fit("fit")))
    assert run(case, offer(case, other)).status == "completed"
    assert statuses(case) == {"fit": "failed"}


def test_a_redo_is_not_counted_for_another_open_step_of_the_same_kind(case):
    plan_of(case, "later", "fit")
    fail(case, offer(case, fit("fit")))
    assert statuses(case) == {"later": "pending", "fit": "failed"}
    run(case, offer(case, fit("fit", "robust")))
    assert statuses(case) == {"later": "pending", "fit": "done"}


def test_an_approved_plan_keeps_the_failure_of_the_work_that_was_approved(case):
    plan_of(case, "fit")
    card = offer(case, fit("fit"))
    store = case.orchestrator.plan_store
    store.save(SESSION, approve(store.current(SESSION)))
    fail(case, card)
    assert run(case, offer(case, fit("fit", "robust"))).status == "completed"
    assert statuses(case) == {"fit": "failed"}


def prepare_as(case, name, *fits):
    """The check before a plan is saved may call the plan's step by another name."""
    prepared = _execute_tool(case, "run_operation", {**_arguments(case, [{**item, "step_id": name} for item in fits]), "prepare_only": True})
    assert prepared.ok and prepared.output["prepared"], prepared


def test_work_finishes_the_step_whose_card_was_prepared_under_another_name(case):
    """Live C2 (2026-12-27): the planned fit ran under its own name, yet the plan still awaited it and asked for approval."""
    prepare_as(case, "full_model", fit("fit", "robust"))
    plan_of(case, "fit")
    plan = case.orchestrator.plan_store.current(SESSION)
    assert plan.steps[0].proposal_ref is not None and awaits_approval(plan)
    assert run(case, offer(case, fit("fit", "robust"))).status == "completed"
    assert statuses(case) == {"fit": "done"} and not awaits_approval(case.orchestrator.plan_store.current(SESSION))


def test_other_work_does_not_finish_a_step_prepared_under_another_name(case):
    prepare_as(case, "full_model", fit("fit", "robust"))
    plan_of(case, "fit")
    assert run(case, offer(case, fit("fit", "robust", outcome="weight"))).status == "completed"
    assert statuses(case) == {"fit": "pending"}


@pytest.mark.parametrize("ran", [["full"], ["full", "extra"]], ids=["alone", "beside-other-work"])
def test_work_goes_to_the_step_it_names_and_not_to_an_earlier_one_of_the_same_kind(case, ran):
    plan_of(case, "short", "full")
    run(case, offer(case, *(fit(name, "robust") for name in ran)))
    assert statuses(case) == {"short": "done" if "extra" in ran else "pending", "full": "done"}


def test_a_failure_is_put_on_the_step_it_names(case):
    plan_of(case, "short", "full")
    fail(case, offer(case, fit("full")))
    assert statuses(case) == {"short": "pending", "full": "failed"}


def test_a_card_with_several_steps_closes_only_the_steps_it_names(case):
    plan_of(case, "short", "middle", "full")
    run(case, offer(case, fit("middle", "robust"), fit("full", "robust")))
    assert statuses(case) == {"short": "pending", "middle": "done", "full": "done"}


def test_named_work_ahead_of_its_prerequisite_closes_no_other_step(case):
    later = {**step("later", "model.ols", "Table"), "depends_on": ["first"]}
    save(case, [step("first", "model.ols", "Table"), later, step("middle", "model.ols", "Table")])
    run(case, offer(case, fit("later", "robust"), fit("middle", "robust")))
    assert statuses(case) == {"first": "pending", "later": "pending", "middle": "done"}


def test_a_card_that_is_one_step_finishes_it_whatever_its_parts_are_called(case):
    save(case, [{**step("check", "model.ols", "Table"), "operation_ids": ["data.subset", "model.ols"]}])
    subset = {"step_id": "drop_high", "operation_id": "data.subset", "spec": {"filters": [{"column": "dose", "op": "lt", "value": 4}]}}
    run(case, offer(case, subset, {**fit("check", "robust"), "depends_on": ["drop_high"]}))
    assert statuses(case) == {"check": "done"}


def test_dependent_steps_run_on_one_card_are_all_finished(case):
    later = {**step("later", "model.ols", "Table"), "depends_on": ["first"]}
    save(case, [later, step("first", "model.ols", "Table")])
    run(case, offer(case, fit("first", "robust"), fit("later", "robust")))
    assert statuses(case) == {"first": "done", "later": "done"}


def test_named_work_is_finished_once_other_work_on_the_card_finishes_its_prerequisite(case):
    later = {**step("later", "model.ols", "Table"), "depends_on": ["prepare"]}
    save(case, [step("prepare", "data.subset", "Table"), later])
    subset = {"step_id": "drop_high", "operation_id": "data.subset", "spec": {"filters": [{"column": "dose", "op": "lt", "value": 4}]}}
    run(case, offer(case, subset, {**fit("later", "robust"), "depends_on": ["drop_high"]}))
    assert statuses(case) == {"prepare": "done", "later": "done"}


def test_other_work_on_the_card_goes_to_one_open_step_each(case):
    count = "statistical.explore"
    save(case, [step("teams", count, "Table"), step("doses", count, "Table"), step("fit", "model.ols", "Table")])
    counts = [{"step_id": f"count_{column}", "operation_id": count, "spec": {"operation": "tabulate", "selected_columns": [column], "options": {}}}
              for column in ("team", "dose")]
    run(case, offer(case, *counts, fit("fit", "robust")))
    assert statuses(case) == {"teams": "done", "doses": "done", "fit": "done"}
