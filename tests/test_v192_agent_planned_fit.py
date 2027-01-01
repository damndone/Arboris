"""A plan that names a model family is checked against the fit that carried it out."""
from copy import deepcopy

import pandas as pd
import pytest

from tests import test_read_only_analysis as sample
from tests.test_agent_plan_preflight import SESSION, _arguments
from tests.test_v192_agent_completion_plan_obligations import call, confirm, runtime_for, step
from workbench.agent.completion import partial_notice, verification_view


def fit(step_id, *predictors, **fields):
    return {"step_id": step_id, "operation_id": "model.ols", "depends_on": [],
            "spec": {"outcome": "wage", "predictors": list(predictors), **fields}}


def run(runtime, declared):
    output = call(runtime, "run_operation", _arguments(runtime, [deepcopy(declared)]))
    assert output["requires_confirmation"]
    confirm(runtime, output["proposal"])
    record = next(item for item in runtime.orchestrator.operation_store.list_records()
                  if item.proposal_id == output["proposal"]["proposal_id"])
    assert record.status == "completed", record.error
    state, = record.outputs["workflow_state"]["steps"].values()
    branch, = state["model_branches"]
    return {"run_id": branch["run_id"], "artifact_id": branch["model_id"]}


def planned(runtime, *declared, delivers=None):
    names = [item["step_id"] for item in declared]
    return call(runtime, "update_plan", {
        "question": "Estimate wage on education and experience.", "criteria": [],
        "steps": [step(name, "model.ols", "Estimates") for name in names],
        "completion": {"scope": "analysis", "playbooks": ["ols"],
                       "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id},
                       "requirements": [{"id": item["step_id"], "covers": [{"step_id": item["step_id"], "output_index": 0}],
                                         "operation": {key: deepcopy(item[key]) for key in ("step_id", "operation_id", "spec")},
                                         **({"delivers": delivers[item["step_id"]]} if item["step_id"] in (delivers or {}) else {})}
                                        for item in declared]}})


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    rows = range(60)
    frame = pd.DataFrame({"educ": [8 + i * 7 % 11 for i in rows], "exper": [i * 13 % 17 for i in rows]})
    frame["wage"] = 3 + frame.educ * .8 + frame.exper * .2 + [((i * 29) % 19 - 9) / 5 for i in rows]
    monkeypatch.setattr(sample, "_frame", lambda: frame)
    built = runtime_for(tmp_path)
    built.repository.append(SESSION, "message", {"role": "user", "content": "Save the wage regression as a plan, then run it."})
    return built


def test_an_empty_list_of_named_results_is_the_same_as_none(runtime):
    """Live acceptance C1 on 798e8a09d: the model listed no named result as [] and the plan was refused."""
    def requirements():
        return runtime.orchestrator.plan_store.current(SESSION).completion["requirements"]

    declared = fit("base", "educ")
    saved = planned(runtime, declared, delivers={"base": []})
    assert saved["saved"], saved
    assert "delivers" not in requirements()[0]
    again = planned(runtime, declared)
    assert again["saved"], again
    with pytest.raises(AssertionError, match="'unknown' is not one of"):
        planned(runtime, declared, delivers={"base": ["unknown"]})


@pytest.mark.parametrize("fields", [{}, {"covariance": "hc3"}])
def test_the_planned_fit_is_verified_and_is_the_main_model(runtime, fields):
    earlier = run(runtime, fit("base", "educ"))
    declared = fit("with_exper", "educ", "exper", **fields)
    saved = planned(runtime, declared)
    assert saved["saved"], saved
    stored = runtime.orchestrator.plan_store.current(SESSION).completion["requirements"][0]["operation"]
    assert stored["operation_id"] == "model.genesis" and stored["spec"]["covariance"] == "hc3"
    main = run(runtime, declared)
    checked = call(runtime, "inspect_analysis_completion", {})
    row, = checked["criteria_verification"]["requirements"]
    assert row["status"] == "verified" and [{k: ref[k] for k in main} for ref in row["verified_artifacts"]] == [main]
    assert {"ols:primary", "sensitivity", "diagnostics"} <= set(checked["bound_by_workbench"])
    assert not checked.get("primary_candidates") and earlier != main
    assert not any(code.startswith(("ols:model", "ols:diagnostics")) for code in checked["missing"])


def test_a_fit_with_other_predictors_does_not_carry_out_the_plan(runtime):
    run(runtime, fit("base", "educ"))
    planned(runtime, fit("with_exper", "educ", "exper"))
    run(runtime, fit("with_exper", "exper"))
    checked = call(runtime, "inspect_analysis_completion", {})
    row, = checked["criteria_verification"]["requirements"]
    assert row["status"] == "unverified" and "ols:primary" not in checked["bound_by_workbench"]


@pytest.mark.parametrize("comparison_named", [False, True])
def test_two_planned_fits_stay_a_choice_unless_one_is_the_named_comparison(runtime, comparison_named):
    first, second = fit("main", "educ", "exper"), fit("shorter", "educ")
    planned(runtime, first, second, delivers={"shorter": ["robustness_check"]} if comparison_named else None)
    run(runtime, first)
    run(runtime, second)
    checked = call(runtime, "inspect_analysis_completion", {})
    assert ("ols:primary" in checked["bound_by_workbench"]) is comparison_named
    if comparison_named:
        return
    assert set(checked["primary_candidates"]) == {"ols"}
    view = verification_view({**checked, "verified_artifact_count": 1}, claimed=True)
    assert view["unverified"][0] == "OLS: several fits exist and none is chosen as the main model."
    assert not any("diagnostics" in line or "comparison" in line for line in view["unverified"])
    assert "还没有选定主模型" in partial_notice(checked, "zh")


def described(runtime, *declared):
    return call(runtime, "update_plan", {
        "question": "Estimate wage on education and experience.", "criteria": ["Report the coefficients of the new fit."],
        "steps": [step(item["step_id"], "model.ols", "Estimates") for item in declared],
        "completion": {"scope": "analysis", "playbooks": ["ols"],
                       "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}}})


@pytest.mark.parametrize("steps", [1, 2])
def test_a_plan_written_in_words_still_knows_the_fit_its_only_step_ran(runtime, steps):
    """Live acceptance C2 on a19c0f77d (2026-12-26): the plan described its one step in prose, the step ran, and the
    delivery check said that several fits exist and none is chosen."""
    run(runtime, fit("base", "educ"))
    declared = [fit("with_exper", "educ", "exper"), fit("only_exper", "exper")][:steps]
    saved = described(runtime, *declared)
    assert saved["saved"], saved
    fits = [run(runtime, item) for item in declared]
    checked = call(runtime, "inspect_analysis_completion", {})
    assert ("ols:primary" in checked["bound_by_workbench"]) is (steps == 1)
    assert bool(checked.get("primary_candidates")) is (steps == 2) and len(fits) == steps
    assert checked["criteria_not_machine_checked"] and checked["status"] == "partial"


def test_a_definition_compared_by_likelihood_keeps_the_model_based_covariance():
    from workbench.agent.operations import requirement_operations

    logit = {"step_id": "short", "operation_id": "model.logit", "spec": {"outcome": "union", "predictors": ["educ"]}}
    long = {**logit, "step_id": "long", "spec": {"outcome": "union", "predictors": ["educ", "exper"]}}
    ratio = {"step_id": "lr", "operation_id": "postestimation.lr",
             "spec": {"restricted_model_ref": "step:short:short", "full_model_ref": "step:long:long"}}
    alone, = requirement_operations([logit])
    compared = requirement_operations([logit, long, ratio])
    assert [item["operation_id"] for item in compared] == ["model.genesis", "model.genesis", ratio["operation_id"]]
    assert "covariance" not in compared[0]["spec"] and compared[2] == ratio
    assert alone["spec"]["branches"][0]["branch_id"] == "short"
