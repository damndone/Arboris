"""v1.8.10 step 7: named tests and descriptives by group, through the path the Agent and workflows use.

Each group's test equals running the test on that group's rows alone. Each test's p-values are also
adjusted across the groups (Holm, Benjamini-Hochberg), the ledger counts one test per group, and the
result reaches the Agent with its groups. Until 2026-12-18 these tests called the helper directly
while the registered contracts refused options.by_group, so the capability shipped unreachable.
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from tests.test_read_only_analysis import _Fixture
from workbench import analysis_ledger
from workbench.agent.context_tools import _public_operation_artifact_result
from workbench.agent.workflow_capability_registry import workflow_capability_registry
from workbench.agent.workflow_contracts import validate_workflow_steps
from workbench.analysis_ledger import LedgerEntry, LedgerStep
from workbench.combinators.by_group import BY_GROUP_OPEN, MISSING_GROUP, adjust_p_values
from workbench.contracts.common.errors import OperationValidationError
from workbench.statistical_exploration import ExplorationSpec, execute_exploration

TEST_CASES = {
    "test.t_tests": ["y", "treated"],
    "test.chi_square": ["treated", "answer"],
    "test.correlations": ["y", "x"],
}


def _frame() -> pd.DataFrame:
    rng = np.random.default_rng(11)
    n = 600
    frame = pd.DataFrame({
        "region": rng.choice(["east", "north", "south"], n),
        "treated": rng.choice(["no", "yes"], n),
        "answer": rng.choice(["agree", "disagree"], n),
        "x": rng.normal(size=n),
    })
    frame["y"] = 0.4 * frame["x"] + (frame["treated"] == "yes") * 0.3 + rng.normal(size=n)
    frame.loc[frame.index[:40], "region"] = np.nan
    return frame


def _request(capability: str, by_group: str | None = None) -> dict:
    options = {"by_group": by_group} if by_group else {}
    return {"operation_id": capability, "input_mode": "frame",
            "column_bindings": {"columns": TEST_CASES[capability]}, "options": options}


def _run(frame: pd.DataFrame, capability: str, by_group: str | None = None) -> dict:
    _, execution = workflow_capability_registry().require(capability).execute_with_context(
        frame, _request(capability, by_group))
    return execution.payload


def test_every_open_test_is_covered_here() -> None:
    open_tests = {name for name in BY_GROUP_OPEN if name.startswith("test.")}
    assert open_tests <= set(TEST_CASES)


@pytest.mark.parametrize("capability", sorted(TEST_CASES))
def test_the_registered_contract_accepts_by_group_for_an_open_test(capability: str) -> None:
    request = _request(capability, "region")
    validate_workflow_steps([{"step_id": "s", "operation_id": capability,
                              "spec": {key: request[key] for key in ("input_mode", "column_bindings", "options")}}])


@pytest.mark.parametrize(("capability", "by_group", "message"), [
    ("test.nonparametric", "region", "by_group"),
    ("test.t_tests", "treated", "does not read"),
])
def test_by_group_is_refused_for_a_test_not_open_to_it_and_for_a_column_the_test_reads(capability, by_group, message):
    columns = TEST_CASES.get(capability, ["y", "treated"])
    with pytest.raises(OperationValidationError, match=message):
        validate_workflow_steps([{"step_id": "s", "operation_id": capability, "spec": {
            "input_mode": "frame", "column_bindings": {"columns": columns}, "options": {"by_group": by_group}}}])


@pytest.mark.parametrize("capability", sorted(TEST_CASES))
def test_each_group_equals_running_the_test_on_its_rows(capability: str) -> None:
    frame = _frame()
    payload = _run(frame, capability, "region")
    result = payload["result"]
    groups = result["by_group"]["groups"]
    assert [group["key"] for group in groups] == ["east", "north", "south", MISSING_GROUP]
    assert result["by_group"]["estimated_groups"] == payload["ledger_count"] == 4
    for group in groups:
        rows = frame[frame["region"].isna()] if group["key"] == MISSING_GROUP else frame[frame["region"] == group["key"]]
        alone = _run(rows, capability)["result"]["results"]
        mine = [row for row in result["results"] if row["group"] == group["key"]]
        assert len(mine) == len(alone)
        for ours, reference in zip(mine, alone):
            assert ours["test_id"] == reference["test_id"]
            assert ours["statistic"] == reference["statistic"]
            assert ours["p_value"] == reference["p_value"]
    for test_id in {row["test_id"] for row in result["results"]}:
        rows = [row for row in result["results"] if row["test_id"] == test_id]
        p_values = [row["p_value"] for row in rows]
        assert [row["p_value_holm_across_groups"] for row in rows] == pytest.approx(adjust_p_values(p_values, "holm"))
        assert [row["p_value_bh_across_groups"] for row in rows] == pytest.approx(adjust_p_values(p_values, "bh"))


def test_without_by_group_the_result_is_unchanged() -> None:
    frame = _frame()
    payload = _run(frame, "test.t_tests")
    assert "by_group" not in payload["result"] and "ledger_count" not in payload


def test_a_run_with_no_estimable_group_is_refused_with_each_reason() -> None:
    frame = _frame()
    frame = frame[frame["region"].isin(["east", "north"])].copy()
    frame["treated"] = np.where(frame["region"] == "east", "yes", "no")
    with pytest.raises(ValueError, match="could not be estimated in any group of region.*east: .*north: "):
        _run(frame, "test.t_tests", "region")


@pytest.mark.parametrize("capability", sorted(TEST_CASES))
def test_the_grouped_result_reaches_the_agent_with_its_groups(capability: str) -> None:
    public, _ = _public_operation_artifact_result("workflow_capability_result", {"result": _run(_frame(), capability, "region")})
    text = json.dumps(public, ensure_ascii=False, default=str)
    assert len(text) <= 6000, len(text)
    assert "comparing_groups" in text and "p_value_holm_across_groups" in text
    assert {row["group"] for row in public["results"]} == {"east", "north", "south", MISSING_GROUP}


def test_an_agent_workflow_runs_a_test_by_group_and_the_ledger_counts_each_group(tmp_path) -> None:
    fixture = _Fixture(tmp_path)
    receipt = fixture.propose([{"step_id": "tt", "operation_id": "test.t_tests", "spec": {
        "input_mode": "frame", "column_bindings": {"columns": ["wage", "group"]}, "options": {"by_group": "region"}}}])

    assert receipt["executed"] is True and receipt["operation"]["status"] == "completed", receipt
    [step] = receipt["results"]
    public = step["artifacts"][0]["result"]
    assert {row["group"] for row in public["results"]} == {"north", "south", "west"}
    assert public["by_group"]["estimated_groups"] == 3
    assert receipt["inferential_tests_run_this_session"] == 3
    [entry] = analysis_ledger.read(fixture.project_root)
    assert entry["inferential_steps"] == 3


def test_descriptives_by_group_list_the_missing_group() -> None:
    frame = _frame()
    result = execute_exploration(frame, ExplorationSpec(
        operation="summarize", selected_columns=("y",), filters=(), options={"group_by": "region"},
    ))
    values = [group["value"] for group in result["groups"]]
    assert values == ["east", "north", "south", MISSING_GROUP]
    missing = result["groups"][-1]
    assert missing["missing_group"] is True
    alone = execute_exploration(frame[frame["region"].isna()], ExplorationSpec(
        operation="summarize", selected_columns=("y",), filters=(), options={},
    ))
    assert json.dumps(missing["variables"], sort_keys=True, default=str) == json.dumps(
        alone["variables"], sort_keys=True, default=str)


def test_the_ledger_counts_one_test_per_group() -> None:
    entry = LedgerEntry(actor="agent", authorized_by="read_only_policy", source="operation.multi_step",
                        status="completed",
                        steps=(LedgerStep.of("test.t_tests", "s1", tests=4), LedgerStep.of("test.chi_square", "s2")))
    assert entry.to_dict()["inferential_steps"] == 5
