"""A step that ran and refused to compute is never shown as a computed result.

Recorded on the v1.9.2 candidate (2026-12-24): causal direction on `score` and the binary `training` saved a refusal
with no graph, and the result card said "Completed". Every reader below takes the outcome from the same record.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from tests.test_data_column_cast import _source_project
from tests.test_manual_operations import _post, client  # noqa: F401
from tests.workflow_fixtures import dependent_step, workflow_step
from workbench.agent.operation_outcome import outcome_text
from workbench.agent.operation_states import receipt_state
from workbench.repository.operation_records import OperationRecordStore
from workbench.services import calculation_outcome as outcomes

REFUSED = {"test_type": "causal_direction", "status": "refused", "reason": "needs continuous variables",
           "incompatible_columns": ["training"], "alternatives": ["test.t_tests", "test.nonparametric"]}
FITTED = {"test_type": "causal_direction", "effect": {"coefficient": 0.4}}


def _frame(rows=240):
    rng = np.random.default_rng(11)
    first = rng.uniform(-1, 1, rows)
    return pd.DataFrame({"score": 0.8 * first + rng.uniform(-1, 1, rows), "hours": first,
                         "training": np.arange(rows) % 2, "region": np.array(["north", "south", "west"])[np.arange(rows) % 3]})


@pytest.fixture
def source(tmp_path):
    root, run_id, artifact_id = _source_project(tmp_path, _frame())
    return root, {"kind": "dataset_node", "run_id": run_id, "node_id": "stage:source", "artifact_id": artifact_id}


def _direction(step_id, *columns):
    return workflow_step(step_id, "test.causal_direction", {
        "input_mode": "frame", "column_bindings": {"columns": list(columns)}, "options": {}})


def _summary(step_id, **spec):
    return workflow_step(step_id, "statistical.explore", {
        "operation": "summarize", "selected_columns": ["score"], **spec})


def _failing(step_id):
    return workflow_step(step_id, "statistical.explore", {
        "operation": "tabulate", "selected_columns": ["score"], "options": {"frequency_weight": "score"},
        "filters": [{"column": "score", "operator": "gt", "value": 100}]})


def _run(client, source, steps, request_id="calculation"):  # noqa: F811
    root, target = source
    response = _post(client, root, {"mode": "execute", "request_id": request_id, "target": target, "steps": steps})
    assert response.status_code == 200, response.text
    return response.json()


def _record(source, outcome):
    return OperationRecordStore(source[0] / "workbench", create=False).get(outcome["operation_record_id"])


@pytest.mark.parametrize(("result", "state", "alternatives"), [
    ({"result": {"results": [FITTED]}}, "computed", None),
    ({"results": [FITTED, FITTED]}, "computed", None),
    ({"result": {"results": [REFUSED]}}, "not_applicable", ["test.t_tests", "test.nonparametric"]),
    ({"result": {"results": [{**REFUSED, "incompatible_columns": []}]}}, "refused", ["test.t_tests", "test.nonparametric"]),
    ({"result": {"results": [FITTED, REFUSED]}}, "partial", ["test.t_tests", "test.nonparametric"]),
    ({**REFUSED}, "not_applicable", ["test.t_tests", "test.nonparametric"]),
    ({"result": {"results": []}}, "computed", None),
    ({"result": {"results": [{"estimate": None, "status": "unavailable"}, FITTED]}}, "computed", None),
    (None, "computed", None),
])
def test_a_saved_result_is_read_by_the_status_its_rows_declare(result, state, alternatives):
    found = outcomes.result_calculation(result)
    assert found["state"] == state and found.get("alternatives") == alternatives


def test_many_reasons_are_cut_with_their_number():
    rows = [{**REFUSED, "reason": f"reason {i}."} for i in range(5)]
    assert outcomes.result_calculation({"results": rows})["reason"] == (
        "reason 0. reason 1. reason 2. And 2 more reasons in the saved result.")


@pytest.mark.parametrize(("states", "whole"), [
    (["computed", "computed"], "computed"), (["computed", "refused"], "partial"), (["partial"], "partial"),
    (["not_applicable"], "not_applicable"), (["refused", "not_applicable"], "refused"),
    (["failed", "blocked"], "failed"), (["computed", "failed", "blocked"], "partial"),
    (["cancelled", "cancelled"], "cancelled"), (["computed", "pending"], None), ([], None),
])
def test_an_operation_is_computed_only_when_every_step_is(states, whole):
    assert outcomes.overall([{"state": state} for state in states]) == whole


def test_the_result_card_separates_a_refusal_from_a_computed_step(client, source):  # noqa: F811
    computed = _run(client, source, [_direction("both", "score", "hours")], "computed")
    assert computed["calculation"]["state"] == computed["steps"][0]["calculation"]["state"] == "computed"

    refused = _run(client, source, [_direction("pair", "score", "training")], "refused")
    step, = refused["steps"]
    assert refused["status"] == step["status"] == "completed", "The request was handled and its record is final"
    assert refused["calculation"]["state"] == step["calculation"]["state"] == "not_applicable"
    assert "training" in step["calculation"]["reason"]
    assert {"operation_id": "test.t_tests", "title": "t-test (two groups)"} in step["calculation"]["alternatives"]


def test_a_preview_already_names_the_method_that_will_give_no_result(client, source):  # noqa: F811
    root, target = source
    request = {"mode": "preview", "request_id": "ahead", "target": target}

    def preview(*steps):
        return _post(client, root, {**request, "request_id": f"ahead-{len(steps)}-{steps[0]['step_id']}",
                                    "steps": list(steps)}).json()

    refused = preview(_direction("pair", "score", "training"))
    assert refused["status"] == "awaiting_confirmation"
    assert refused["calculation"]["state"] == refused["steps"][0]["calculation"]["state"] == "not_applicable"
    assert not any("pair" in line for line in refused["expected_effect"]), "The step carries the reason, once"
    run = _run(client, source, [_direction("pair", "score", "training")], "after")
    assert refused["steps"][0]["calculation"] == run["steps"][0]["calculation"]

    mixed = preview(_summary("one"), _direction("pair", "score", "training"))
    assert [step["calculation"]["state"] for step in mixed["steps"]] == ["pending", "not_applicable"]
    assert mixed.get("calculation") is None

    ready = preview(_direction("both", "score", "hours"))
    assert ready["steps"][0]["calculation"]["state"] == "pending" and ready.get("calculation") is None


def test_independent_steps_keep_their_own_outcome(client, source):  # noqa: F811
    outcome = _run(client, source, [_summary("one"), _direction("pair", "score", "training"),
                                    _direction("both", "score", "hours")])
    assert [step["calculation"]["state"] for step in outcome["steps"]] == ["computed", "not_applicable", "computed"]
    assert outcome["calculation"]["state"] == "partial"


def test_columns_a_method_cannot_compare_are_a_refusal_with_the_methods_that_can(client, source):  # noqa: F811
    root, target = source
    outcome = _run(client, source, [workflow_step("means", "test.t_tests", {
        "input_mode": "frame", "column_bindings": {"columns": ["score", "region"]}, "options": {}})])
    step, = outcome["steps"]
    assert outcome["status"] == step["status"] == "failed"
    assert outcome["calculation"]["state"] == step["calculation"]["state"] == "not_applicable"
    assert step["calculation"]["reason"].startswith("No estimable comparison for the declared columns (score: ")
    assert "region: " in step["calculation"]["reason"] and "3 values" in step["calculation"]["reason"]
    assert "test.anova" in [item["operation_id"] for item in step["calculation"]["alternatives"]]
    assert "test.anova" in step["error"], "The Agent's text keeps naming the operations"


def test_a_failed_step_and_what_it_blocks_are_not_refusals(client, source):  # noqa: F811
    outcome = _run(client, source, [_summary("one"), _failing("bad"),
                                    dependent_step("after", "statistical.explore", ["bad"], _summary("x")["spec"])])
    assert [step["calculation"]["state"] for step in outcome["steps"]] == ["computed", "failed", "blocked"]
    assert outcome["steps"][1]["calculation"]["reason"] == outcome["steps"][1]["error"]
    assert outcome["calculation"]["state"] == "partial" and outcome["status"] == "failed"


def test_a_record_saved_before_the_outcome_was_kept_reads_the_same(client, source):  # noqa: F811
    outcome = _run(client, source, [_direction("pair", "score", "training")])
    root = source[0]
    record = _record(source, outcome).to_dict()
    for step in record["outputs"]["workflow_state"]["steps"].values():
        assert step.pop("calculation")["state"] == "not_applicable"
    assert outcomes.record_calculations(record)["pair"]["state"] == "not_applicable"
    assert json.loads((root / "workbench/workflows" / f"{outcome['workflow_id']}.jsonl").read_text().splitlines()[-1])


def test_the_agent_is_told_the_method_gave_no_result(client, source):  # noqa: F811
    from workbench.agent.context_tools import NodeOperationContextProvider

    outcome = _run(client, source, [_direction("pair", "score", "training")])
    record = _record(source, outcome)
    results = NodeOperationContextProvider(source[0]).executed_workflow_results(record)
    assert results[0]["calculation"]["state"] == "not_applicable"
    text = outcome_text({"operation_record_id": record.record_id, "operation_id": record.operation_id,
                         "status": "completed", "results": results})
    assert "Step pair ran, but its method does not apply to these inputs and computed no estimate" in text
    receipt = {"ok": True, "output": {"executed": True, "operation": {"record_id": record.record_id,
                                                                      "status": "completed"}, "results": results}}
    assert receipt_state(receipt) == "not_computed"
    mixed = {"ok": True, "output": {**receipt["output"], "results": [*results, {"status": "completed"}]}}
    assert receipt_state(mixed) == "partial"


def test_a_refusal_is_evidence_but_not_a_computed_result(client, source):  # noqa: F811
    from workbench.services.model_evidence import ModelEvidence, computed_result, registered_result

    for request_id, columns, computed in (("yes", ("score", "hours"), True), ("no", ("score", "training"), False)):
        outcome = _run(client, source, [_direction("pair", *columns)], request_id)
        artifact, = outcome["steps"][0]["artifact_refs"]
        products = ModelEvidence(source[0])
        ref = {"run_id": artifact["run_id"], "artifact_id": artifact["artifact_id"]}
        loaded = products.load(ref)
        assert registered_result(products, ref, loaded) is True
        assert computed_result(products, ref, loaded) is computed


def test_completion_needs_more_than_a_refusal(client, source):  # noqa: F811
    from workbench.agent.completion import evaluate
    from workbench.services.research_history import registered_workflow_source

    root, target = source
    bound = registered_workflow_source(root, {"run_id": target["run_id"], "node_ref": target["node_id"]}).view()
    contract = {"playbooks": [], "source": bound, "scope": "question"}
    for request_id, columns, missing in (("yes", ("score", "hours"), []),
                                         ("no", ("score", "training"), ["question:computed_source_bound_result"])):
        outcome = _run(client, source, [_direction("pair", *columns)], request_id)
        artifact, = outcome["steps"][0]["artifact_refs"]
        checked = evaluate(root, contract, {"results": [{"run_id": artifact["run_id"],
                                                         "artifact_id": artifact["artifact_id"]}]}, suggest=True)
        assert checked["missing"] == missing, checked
    assert checked["next_step"].startswith("The selected result is a refusal, not an estimate: causal_direction needs")
    assert "test.t_tests" in checked["next_step"] and "same request again" in checked["next_step"]


def test_the_run_and_its_report_draft_name_the_method_that_gave_no_result(client, source):  # noqa: F811
    from workbench.services.manual_reports import build_manual_report_draft
    from workbench.services.research_history import post_estimation_page

    outcome = _run(client, source, [_direction("pair", "score", "training")])
    root, target = source
    entry, = post_estimation_page(root, target["run_id"])[0]
    assert outcomes.result_calculation(entry["result"])["state"] == "not_applicable"
    limits = build_manual_report_draft(root / "runs" / target["run_id"])["limitations"]
    assert any(item.startswith("Causal direction of a pair gave no result: ") and "training" in item for item in limits)
    assert outcome["steps"][0]["calculation"]["state"] == "not_applicable"


def test_an_interrupted_step_waits_and_a_restored_one_keeps_its_outcome(source):
    from workbench.services.workflow_state import WorkflowStepState

    assert outcomes.step_calculation({"status": "running"})["state"] == "pending"
    assert outcomes.step_calculation(None)["state"] == "pending"
    kept = WorkflowStepState("pair", "sha", "completed", calculation={"state": "not_applicable", "reason": "r"})
    again = WorkflowStepState.from_dict(kept.to_dict())
    assert again == kept and again.restore().calculation == kept.calculation
    assert "calculation" not in WorkflowStepState("pair", "sha", "completed").to_dict()


def test_only_a_refusal_by_the_method_counts_as_one():
    from workbench.research_contracts import NoEstimableResult
    from workbench.services.workflow import StepComputationFailed
    from workbench.statistical_test_values import StatisticalTestContractError

    wrapped = ValueError("test.t_tests: one group")
    wrapped.__cause__ = StatisticalTestContractError("one group")
    assert outcomes.refused_failure(wrapped) == {"state": "refused", "reason": "test.t_tests: one group"}
    assert outcomes.refused_failure(StepComputationFailed("not positive definite", refused=True))["state"] == "refused"
    assert outcomes.refused_failure(StepComputationFailed("worker stopped")) is None
    assert outcomes.refused_failure(OSError("disk full")) is None
    assert outcomes.refused_failure(NoEstimableResult("m", reason="No comparison.", alternatives=[]))["state"] == "refused"
