"""A plan update that leaves out steps keeps them, as it keeps the question and criteria.

2026-11-08 NVIDIA position binary_logit.specific.r1: the Agent sent update_plan with only a
completion contract; the schema refused it ("'steps' is a required property") and it resent the
whole plan, one model request for nothing. A first plan still needs its steps.
"""
from __future__ import annotations

import asyncio

from jsonschema import Draft202012Validator

from tests.test_read_only_analysis import _Fixture
from workbench.agent.toolsets import _UPDATE_PLAN_SCHEMA

QUESTION = "How does income relate to the probability of owning a home?"
STEPS = [{"step_id": "explore", "title": "Explore", "operation_ids": ["statistical.explore"]}]


def _update(runtime, arguments):
    result = asyncio.run(runtime.orchestrator.tool_registry("chain-a").execute(
        {"tool_call_id": "plan", "tool_id": "update_plan", "arguments": arguments}, session_id="chain-session"))
    return result


def test_the_schema_no_longer_requires_steps():
    assert Draft202012Validator(_UPDATE_PLAN_SCHEMA).is_valid({"question": QUESTION})


def test_an_update_without_steps_keeps_the_current_steps(tmp_path):
    runtime = _Fixture(tmp_path / "project")
    runtime.repository.append("chain-session", "message", {"role": "user", "content": QUESTION})
    first = _update(runtime, {"question": QUESTION, "criteria": ["Fixed before results"], "steps": STEPS})
    assert first.ok and first.output.get("saved") is not False, first.output
    later = _update(runtime, {"criteria": ["Fixed before results", "Report the marginal effect"]})
    assert later.ok and later.output.get("saved") is not False, later.output
    plan = runtime.orchestrator.plan_store.current("chain-session")
    assert [step.step_id for step in plan.steps] == ["explore"] and plan.question == QUESTION
    assert list(plan.criteria) == ["Fixed before results", "Report the marginal effect"]


def test_a_first_plan_without_steps_is_refused(tmp_path):
    runtime = _Fixture(tmp_path / "project")
    runtime.repository.append("chain-session", "message", {"role": "user", "content": QUESTION})
    result = _update(runtime, {"question": QUESTION})
    assert result.output.get("saved") is False and "steps" in result.output["error"]
