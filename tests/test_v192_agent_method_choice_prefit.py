"""A fit that departs from delivered design advice is refused before it runs unless it carries its pre-fit reason.

On the dev18 survival task the advice, built from the seed OLS run, named only ols; the Agent fitted Cox, learned of
the missing pre-fit reason only from the completion check, and could then never finish (2026-12-06).
"""
import pytest

from workbench.agent.completion_method_choice import _unexplained_departures
from workbench.design_advisor import departs_from_advice

ADVICE = {"outcome": "months", "candidates": [{"family": "ols"}]}


def workflow(family, outcome="months", branch="main"):
    step = {"step_id": "fit", "operation_id": "model.genesis",
            "spec": {"model_family": family, "branches": [{"branch_id": branch, "outcome": outcome}]}}
    return {"operation_id": "operation.multi_step", "changes": {"steps": [step]}}, [step]


@pytest.mark.parametrize(("family", "departs"), [
    ("ols", False), ("ols_robust", False), ("survival_cox", True), ("glm", False),
])
def test_departure_is_judged_only_for_families_fixed_before_the_fit(family, departs):
    assert departs_from_advice(ADVICE, family) is departs
    assert departs_from_advice({"outcome": "months", "candidates": []}, family) is False


def test_an_unexplained_departure_names_the_fit_and_the_advised_families():
    arguments, steps = workflow("survival_cox")
    message = _unexplained_departures(arguments, steps, ADVICE, [])
    assert "survival_cox" in message and "(ols)" in message and "step_id fit, branch_id main" in message
    assert _unexplained_departures(arguments, steps, ADVICE, [{"step_id": "fit", "branch_id": "main", "reason": "r"}]) is None


def test_fits_of_other_outcomes_and_advised_families_need_no_reason():
    for arguments, steps in (workflow("survival_cox", outcome="age"), workflow("ols")):
        assert _unexplained_departures(arguments, steps, ADVICE, []) is None


def test_a_rerun_that_switches_family_needs_one_reason():
    rerun = {"operation_id": "model.rerun", "changes": {"model_type": "survival_cox"}}
    assert "one item with only reason" in _unexplained_departures(rerun, [], ADVICE, [])
    assert _unexplained_departures(rerun, [], ADVICE, [{"reason": "censored durations"}]) is None
    assert _unexplained_departures({"operation_id": "model.rerun", "changes": {}}, [], ADVICE, []) is None


@pytest.mark.parametrize(("key", "named"), [
    ((None, None), "no step_id or branch_id"), (("report", "main"), "step_id report, branch_id main"),
])
def test_a_misplaced_reason_lists_the_fits_and_says_advised_fits_need_none(key, named):
    """dev5 leverage (2026-12-07): the Agent attached a generic reason to an OLS workflow and a diagnostics step and
    spent its requests on refusals that never said the reason was unnecessary."""
    from workbench.agent.completion_method_choice import _unmatched_reason

    _, steps = workflow("ols")
    message = _unmatched_reason(key, steps, ADVICE)
    assert named in message and "step_id fit, branch_id main (ols)" in message
    assert "remove method_choice_reasons" in message
