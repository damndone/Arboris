"""A percent-change answer names its scale; a multiple-choice answer states its option (QR55 classes C and E)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.test_numeric_grounding import ScriptedAdapter
from workbench.agent import convention_check, option_check
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolDefinition, ToolRegistry

LEVEL = {"result_summary": {"checks": [], "model_identity": {"model_family": "ols", "y_variable": "hourly"},
                            "coefficient_rows": [{"variable": "educ", "estimate": 0.81}]}}
LOGGED = {"result_summary": {"checks": [], "model_identity": {"model_family": "ols", "y_variable": "log_hourly"},
                             "coefficient_rows": [{"variable": "educ", "estimate": 0.0411}]}}
PERCENT = "What is the percentage increase in hourly wage per additional year of education?"
CHOICE = ("Will the true impact be A) higher than, B) lower than, C) the same with our estimated impact? "
          "Please answer with A, B, or C.")


def _tool(content):
    return {"role": "tool", "tool_call_id": "c", "content": json.dumps(content)}


@pytest.mark.parametrize("question,asks", [
    (PERCENT, True), ("工资每多一年教育增长百分之几？", True), ("By what percentage does output rise?", True),
    ("By how many percentage points does the probability increase?", False),
    ("What percent of rows are missing?", False), ("What is the mean wage?", False),
])
def test_a_percent_change_question_is_told_apart_from_percentage_points_and_shares(question, asks):
    assert convention_check.asks_percent_change(question) is asks


def test_a_percent_answer_from_level_fits_alone_is_found_and_a_named_or_logged_one_passes():
    level = [_tool(LEVEL)]
    assert convention_check.finding(PERCENT, "Each year adds 3.74%.", level) == {"outcomes": ["hourly"]}
    assert convention_check.finding(PERCENT, "Each year adds 3.74% (coefficient divided by the mean).", level) is None
    assert convention_check.finding(PERCENT, "Each year adds 4.11%.", [_tool(LEVEL), _tool(LOGGED)]) is None
    assert convention_check.finding(PERCENT, "Each year adds 0.81 dollars.", level) is None
    assert convention_check.finding(PERCENT, "Each year adds 3.74%.", []) is None


def test_the_convention_correction_names_both_scales_and_the_log_refit():
    text = convention_check.correction_message({"outcomes": ["hourly"]})
    assert "hourly" in text and "log(outcome)" in text and "expm1_percent" in text and "mean" in text


def test_options_are_read_in_order_and_need_at_least_two():
    assert option_check.options(CHOICE) == {"A": "higher than", "B": "lower than",
                                            "C": "the same with our estimated impact"}
    assert option_check.options("Use model A. Report it.") == {}
    assert option_check.options("Which plot? (A) histogram (B) boxplot") == {"A": "histogram", "B": "boxplot"}


def _agent(tmp_path: Path, replies, seed):
    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("s", chain_id="c", role="chain")
    events = AgentEventStream(tmp_path / "workbench")
    tools = ToolRegistry()

    async def handler(arguments, context):
        return seed

    tools.register(ToolDefinition(tool_id="inspect_result_summary", version="v1", input_schema={"type": "object"},
                                  side_effect="none", handler=handler))
    adapter = ScriptedAdapter(replies)
    agent = AgentCore(repository, events, adapter, session_id="s", tools=tools.descriptors(), tool_runtime=tools)
    return agent, adapter, repository


INSPECT = {"tool_call_id": "call-1", "tool_id": "inspect_result_summary", "arguments": {}}


@pytest.mark.parametrize("question,seed,draft,final,check", [
    (PERCENT, LEVEL, "Each year raises the wage by 0.81%.",
     "Each year raises the wage by 0.81 dollars; as a percentage, relative to the mean or from a log model.",
     convention_check),
])
def test_a_refused_draft_goes_back_once_and_the_person_sees_only_the_revision(tmp_path, question, seed, draft,
                                                                            final, check):
    agent, adapter, repository = _agent(tmp_path, [INSPECT, draft, final], seed)
    assert asyncio.run(agent.prompt(question)) == final
    assistant = [e.payload for e in repository.get_branch("s") if e.payload.get("role") == "assistant"]
    assert assistant[-2]["stop_reason"] == "revised" and check.MESSAGE_NAME in assistant[-2]
    correction = adapter.requests[-1].messages[-1]
    assert correction["role"] == "user" and correction["name"] == check.MESSAGE_NAME
    from workbench.http.agent_route_projection import _messages
    revised = [m for m in _messages(repository, "s") if m.get("stop_reason") == "revised"]
    assert revised[-1]["withdrawn_by"] == check.MESSAGE_NAME


def test_a_choice_answer_is_not_sent_back_for_restating_its_option(tmp_path):
    """User decision 2026-12-11: over 13 recorded panels the option check fired 41 times and changed no graded answer."""
    agent, adapter, repository = _agent(tmp_path, [INSPECT, "Upward biased. FINAL ANSWER: A"], LEVEL)
    assert asyncio.run(agent.prompt(CHOICE)) == "Upward biased. FINAL ANSWER: A" and len(adapter.requests) == 2
    assert not any(e.payload.get("stop_reason") == "revised" for e in repository.get_branch("s"))
