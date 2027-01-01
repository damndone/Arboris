"""A workflow has run once every operation the step names has its own receipt.

Live acceptance C1 (2026-12-25): the plan named ["operation.multi_step", "model.genesis"]. The workflow ran and recorded
model.genesis, the workflow itself never gets a receipt of its own, and the plan stayed at 0/1 completed steps.
"""
from __future__ import annotations

import pytest

from workbench.agent.plans import mark_covered, merge, parse_steps

WORKFLOW = "operation.multi_step"
KNOWN = {WORKFLOW, "model.genesis", "statistical.explore"}


def _plan(*steps):
    parsed = parse_steps([{"step_id": f"s{index}", "title": "Step", "operation_ids": list(operations)}
                          for index, operations in enumerate(steps)], KNOWN)
    return merge(None, question="Add year", criteria=["Same 60 rows"], steps=parsed, budget=None, allowed_classes=None)


def _statuses(plan):
    return [step.status for step in plan.steps]


@pytest.mark.parametrize("operations", [(WORKFLOW, "model.genesis"), ("model.genesis", WORKFLOW), (WORKFLOW, "model.ols")])
def test_the_step_is_done_once_its_workflow_ran(operations):
    [step] = mark_covered(_plan(operations), ["model.genesis"], "completed").steps
    assert step.status == "done"
    assert sorted(step.completed_operation_ids) == sorted(step.operation_ids)


def test_every_operation_the_step_names_still_needs_its_own_receipt():
    partly = mark_covered(_plan((WORKFLOW, "model.genesis", "statistical.explore")), ["model.genesis"], "completed")
    assert partly.steps[0].status == "pending"
    assert WORKFLOW not in partly.steps[0].completed_operation_ids
    assert _statuses(mark_covered(partly, ["statistical.explore"], "completed")) == ["done"]


def test_one_workflow_can_carry_the_operations_of_several_steps():
    plan = _plan((WORKFLOW, "model.genesis"), (WORKFLOW, "statistical.explore"))
    assert _statuses(mark_covered(plan, ["model.genesis", "statistical.explore"], "completed")) == ["done", "done"]


def test_a_failed_workflow_does_not_complete_the_step():
    assert _statuses(mark_covered(_plan((WORKFLOW, "model.genesis")), ["model.genesis"], "failed")) == ["failed"]


def test_a_step_that_names_only_the_workflow_is_never_completed_by_other_work():
    assert _statuses(mark_covered(_plan((WORKFLOW,)), ["model.genesis"], "completed")) == ["pending"]
