"""A question that asks for several estimands binds every one of them, each with its own evidence.

2026-11-06 risk review, finding 10: "estimate both ATT and ATE and compare them" bound two
estimands, but the completion contract held one target and the check required set equality,
so no plan could be saved (omitting target, ATT or ATE alone all refused) and the task stayed
partial however much work was done.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from tests.test_agent_completion import api, capability_result, checked_question, operation_record, question_contract
from tests.test_read_only_analysis import _Fixture
from workbench.agent.completion import CONTRACT_SCHEMA
from workbench.agent.completion_targets import contract_targets, target_estimands
from workbench.agent.task_requirements import enforce

ATT = {"estimand": "ATT", "outcome": "wage", "treatment": "group"}
ATE = {"estimand": "ATE", "outcome": "wage", "treatment": "group"}
ATC = {"estimand": "ATC", "outcome": "wage", "treatment": "group"}
SOURCE = {"run_id": "r", "artifact_id": "data", "sha256": "a" * 64}
REQUIRED = {"version": "agent.task-requirements/v1", "status": "verified", "scope": "question",
            "estimands": ["ATE", "ATT"], "sources": [{"kind": "user_message"}],
            "latest_request": {"kind": "user_message"}, "request_chain_sha256": "b" * 64, "cursor": None}


def _contract(**fields):
    return {"scope": "question", "playbooks": [], "source": SOURCE, **fields}


@pytest.mark.parametrize("fields,valid", [
    ({"target": ATT}, True),
    ({"targets": [ATT, ATE]}, True),
    ({"targets": [ATT, ATT]}, False),
    ({"targets": [ATT]}, False),
    ({"target": ATT, "targets": [ATT, ATE]}, False),
])
def test_the_contract_takes_one_target_or_a_list_of_distinct_targets(fields, valid):
    assert Draft202012Validator(CONTRACT_SCHEMA).is_valid(_contract(**fields)) is valid


def test_a_single_target_reads_as_a_list_of_one():
    assert contract_targets(_contract(target=ATT)) == [ATT]
    assert target_estimands(_contract(targets=[ATT, ATE])) == {"ATT", "ATE"}
    assert contract_targets(_contract()) == []


@pytest.mark.parametrize("fields,unbound", [
    ({"targets": [ATT, ATE]}, False),
    ({"targets": [ATE, ATT]}, False),
    ({"target": ATT}, True),
    ({"targets": [ATT, ATC]}, True),
    ({}, True),
])
def test_requirements_need_every_requested_estimand(fields, unbound):
    checked = enforce({"scope": "question", "status": "requirements_met", "missing": [], **fields}, REQUIRED)
    assert ("target:requested_estimand_unbound" in checked["missing"]) is unbound


def test_a_request_naming_two_estimands_is_met_only_by_both():
    request = "Estimate both ATT and ATE and compare them."
    both = api().enforce_request_scope({"status": "requirements_met", "missing": [], "targets": [ATT, ATE]}, request)
    one = api().enforce_request_scope({"status": "requirements_met", "missing": [], "target": ATT}, request)
    assert both["missing"] == [] and "target:requested_estimand_unbound" in one["missing"]


def test_each_target_needs_its_own_bound_result(tmp_path):
    contract = {**question_contract(tmp_path), "targets": [ATT, ATE]}
    operation_record(tmp_path, "s1", outputs={"post_estimation_results": [capability_result(tmp_path)]})
    result = checked_question(tmp_path, contract)[0]
    assert result["status"] == "partial" and "target:computed_estimand_not_bound" in result["missing"]
    assert result["unbound_targets"] == [ATT, ATE] and result["targets"] == [ATT, ATE]


def _plan(tmp_path, completion_fields):
    runtime = _Fixture(tmp_path / "project")
    runtime.repository.append("chain-session", "message",
                              {"role": "user", "content": "Estimate both ATT and ATE and compare them."})
    completion = {"scope": "question", "playbooks": [],
                  "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}, **completion_fields}
    arguments = {"question": "Estimate both ATT and ATE and compare them.",
                 "steps": [{"step_id": "effects", "title": "Estimate effects", "operation_ids": ["statistical.explore"]}],
                 "completion": completion}
    result = asyncio.run(runtime.orchestrator.tool_registry("chain-a").execute(
        {"tool_call_id": "plan", "tool_id": "update_plan", "arguments": arguments}, session_id="chain-session"))
    return result.output


def test_a_plan_binding_both_requested_estimands_is_saved(tmp_path):
    output = _plan(tmp_path, {"targets": [
        {"estimand": "ATT", "outcome": "wage", "treatment": "group"},
        {"estimand": "ATE", "outcome": "wage", "treatment": "group"}]})
    assert output.get("saved") is not False and "error" not in output


@pytest.mark.parametrize("fields,message", [
    ({"targets": [{"estimand": "ATT", "outcome": "wage", "treatment": "group"},
                  {"estimand": "ATC", "outcome": "wage", "treatment": "group"}]}, "ATC was not requested"),
    ({"target": {"estimand": "ATT", "outcome": "wage", "treatment": "group"}}, "requested_estimand_unbound"),
])
def test_a_plan_narrowing_or_changing_the_requested_estimands_is_refused(tmp_path, fields, message):
    output = _plan(tmp_path, fields)
    assert output.get("saved") is False and message in output["error"]
