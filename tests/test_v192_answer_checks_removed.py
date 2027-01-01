"""A final answer reaches the person as the model wrote it; results carry conventions as information.

User decision 2026-12-17: the method, convention, convention-field, period, causal-choice and proportion checks
were removed. Over 16 recorded panels (880 task runs) they fired 34 times on 12 distinct tasks; each had been
written for tasks it had failed. Numeric grounding, refusals and permission checks stay. Sessions saved before
the removal still show which check withdrew a draft.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_numeric_grounding import ScriptedAdapter
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolDefinition, ToolRegistry

UNSERVED = {"check_id": "outcome.type_served", "status": "caution", "blinding": "outcome_distribution",
            "summary": "The outcome is binary, and ols is declared for continuous outcomes.",
            "evidence": {"outcome_type": "binary", "family": "ols", "families_serving_outcome_type": ["logit"],
                         "default_family_for_outcome_type": "logit"}}
BINARY_OLS = {"result_summary": {"checks": [UNSERVED], "model_identity": {"model_family": "ols", "y_variable": "owns_home"},
                                 "coefficient_rows": [{"variable": "income_k", "estimate": 0.013042478}]}}
LEVEL = {"result_summary": {"checks": [], "model_identity": {"model_family": "ols", "y_variable": "hourly"},
                            "coefficient_rows": [{"variable": "educ", "estimate": 0.81}]}}
CAUSAL = {"result": {"rows": [{"variables": ["x_level", "y_level"], "most_supported": "x_level -> y_level",
                               "bootstrap_share": {"x_level -> y_level": 0.62, "no direct edge": 0.38}}]}}
INSPECT = {"tool_call_id": "call-1", "tool_id": "inspect_result_summary", "arguments": {}}


def _agent(tmp_path: Path, replies, seed):
    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("s", chain_id="c", role="chain")
    tools = ToolRegistry()

    async def handler(arguments, context):
        return seed

    tools.register(ToolDefinition(tool_id="inspect_result_summary", version="v1", input_schema={"type": "object"},
                                  side_effect="none", handler=handler))
    adapter = ScriptedAdapter(replies)
    agent = AgentCore(repository, AgentEventStream(tmp_path / "workbench"), adapter, session_id="s",
                      tools=tools.descriptors(), tool_runtime=tools)
    return agent, adapter, repository


@pytest.mark.parametrize("question,seed,answer", [
    ("概率变化多少？", BINARY_OLS, "概率增加 0.01304。"),
    ("What is the percentage increase in hourly wage per additional year of education?", LEVEL,
     "Each year raises the wage by 0.81%."),
    ("Does x_level cause y_level? A) x causes y B) y causes x C) no causal relationship", CAUSAL,
     "No direct edge is determined. FINAL ANSWER: C"),
    ("Will the true impact be A) higher than, B) lower than, C) the same? Answer with A, B, or C.", LEVEL,
     "Upward biased. FINAL ANSWER: A"),
])
def test_the_first_final_answer_is_delivered_without_a_correction_round(tmp_path, question, seed, answer):
    agent, adapter, repository = _agent(tmp_path, [INSPECT, answer], seed)
    assert asyncio.run(agent.prompt(question)) == answer and len(adapter.requests) == 2
    assert not any(e.payload.get("stop_reason") == "revised" for e in repository.get_branch("s"))


@pytest.mark.parametrize("name", ["method_check", "period_check", "causal_choice_check"])
def test_a_draft_withdrawn_before_the_removal_still_names_its_check(tmp_path, name):
    from workbench.http.agent_route_projection import _messages

    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("s", chain_id="c", role="chain")
    repository.append("s", "message", {"role": "user", "content": "Which causes which?"})
    repository.append("s", "message", {"role": "assistant", "content": "A draft.", "stop_reason": "revised",
                                       name: {"finding": {"answered": "C"}}})
    repository.append("s", "message", {"role": "assistant", "content": "The answer.", "stop_reason": "stop"})
    revised = [m for m in _messages(repository, "s") if m.get("stop_reason") == "revised"]
    assert revised[-1]["withdrawn_by"] == name


def test_every_name_a_saved_draft_can_carry_is_in_the_response_type():
    from typing import get_args, get_type_hints

    from workbench.agent.core_parts.finish import ANSWER_CHECKS
    from workbench.http.responses.agent import AgentMessage

    named = set(get_args(get_type_hints(AgentMessage, include_extras=True)["withdrawn_by"].__args__[0]))
    assert named == {*ANSWER_CHECKS, "number_check", "plan_check", "delivery_check", "review"}
