"""One explicit group role, the same complete pairs before and after approval."""
from cProfile import Profile

import pandas as pd
import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool
from tests.test_manual_operations import _post, client
from tests.test_research_intents import confirm, design_fixture, target
from workbench.agent.plan_preflight import check_direct_inputs
from workbench.contracts.common.errors import OperationValidationError
from workbench.research_intents import compile_intent
from workbench.statistical_tests import check_welch_columns, run_named_statistical_test

INTENT = {"design": "compare_means", "outcome": "duration", "group": "sector"}
BINDINGS = {"columns": ["sector", "duration"]}
OPTIONS = {"group_column": "sector"}
STEP = {"step_id": "gap", "operation_id": "test.t_tests", "spec": {
    "input_mode": "frame", "column_bindings": BINDINGS, "options": OPTIONS}}
COMPOSE = {"design": "compose", "goals": [{"capability": STEP["operation_id"],
           "bindings": {**BINDINGS, "options": OPTIONS}}]}


def test_sparse_group_is_reported_before_any_approval_or_execution(tmp_path, monkeypatch, client):
    frame = pd.DataFrame({"sector": ["A", "A", "private", "private"], "duration": [1, 2, 4, None]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    manual = _post(client, case.project_root, {"request_id": "sample", "mode": "preview",
                   "target": target(case), "steps": [STEP]})
    assert 400 <= manual.status_code < 500 and "each group" in manual.text, manual.text
    for intent in (INTENT, COMPOSE):
        with pytest.raises(OperationValidationError, match="each group"):
            compile_intent(intent, {}, frame)
    args = _arguments(case, [STEP])
    args["target"].pop("artifact_id")
    refused = _execute_tool(case, "run_operation", args)
    assert not refused.ok and "each group" in str(refused.error_details), "Check the complete sample before review"
    assert "private" not in str(refused.error_details) and not case.orchestrator.operation_store.list_records()


@pytest.mark.parametrize("labels", [[0, 1, 2], ["A", "B", "C"]])
def test_exclude_only_incomplete_pairs_and_never_guess_a_subset(labels):
    a, b, c = labels
    frame = pd.DataFrame({"sector": [a, b, a, b, c, None], "duration": [1, 4, 3, 6, None, 8]})
    compile_intent(COMPOSE, {}, frame)
    row, = run_named_statistical_test(frame, family="t_tests", analysis_columns=list(frame), **OPTIONS)["results"]
    assert row["group_sizes"] == [2, 2] and row["effect"]["difference"] == 3
    frame.loc[4, "duration"] = 0
    for intent in (INTENT, COMPOSE):
        with pytest.raises(OperationValidationError, match="explicit.*subset"):
            compile_intent(intent, {}, frame)


def test_one_validated_sample_for_each_reviewed_design(tmp_path, monkeypatch):
    frame = pd.DataFrame({"sector": [2**60, 2**60 + 1] * 3, "duration": [2, 5, 4, 7, 6, 8]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.read_only_runner = None
    with Profile() as calls:
        result = _execute_tool(case, "run_operation", {"intent": INTENT,
            "source": {"run_id": case.run_id, "node_ref": "stage:source"}})
    assert result.ok and result.output["requires_confirmation"], result
    assert sum(c.callcount for c in calls.getstats() if c.code == check_welch_columns.__code__) == 1


def test_explicit_pair_uses_the_requested_subsample_only_after_review(tmp_path, monkeypatch):
    frame = pd.DataFrame({"sector": list("AABBBBCC"), "region": [1] * 4 + [2] * 4, "duration": range(8)})
    check_direct_inputs(frame, [dict(STEP, spec=dict(STEP["spec"], by_group="region"))])
    case = design_fixture(tmp_path, monkeypatch, frame)
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"}, "intent": INTENT}
    refused = _execute_tool(case, "run_operation", args)
    assert not refused.ok and "explicit subset" in str(refused.error_details)
    select = {"capability": "data.subset", "bindings": {"filters": [
        {"column": "sector", "op": "in", "value": ["A", "C"]}]}}
    pair = dict(COMPOSE, goals=[select, {**COMPOSE["goals"][0], "from": [1]}])
    result = _execute_tool(case, "run_operation", dict(args, intent=pair))
    assert result.ok and result.output["requires_confirmation"] and not case.orchestrator.operation_store.list_records()
    record = confirm(case, result)
    assert record.status == "completed", record.error
    assert record.changes["steps"][1]["spec"]["source"]["from_step"] == "goal1"


def test_empty_sample_and_ambiguous_labels_cannot_support_a_contrast():
    for labels, reason in [([], "Fewer"), ([1, "1"] * 2, "distinct group labels")]:
        frame = pd.DataFrame({"sector": pd.Series(labels, dtype=object), "duration": range(len(labels))})
        with pytest.raises(OperationValidationError, match=reason):
            compile_intent(INTENT, {}, frame)
