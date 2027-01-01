"""A causal estimate is recognised by what its operation declares, and a method question asks for none."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from tests.test_agent_completion import api
from tests.test_agent_multi_target_completion import _plan
from tests.test_data_column_cast import _source_project
from workbench.agent.completion_targets import bind_target_columns, requested_targets
from workbench.agent.workflow import WorkflowExecutor, compile_workflow
from workbench.agent.workflow_runtime import build_workflow_step_executor
from workbench.contracts.causal_estimates import CAUSAL_ESTIMATES
from workbench.contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

TARGET = {"estimand": "ATT", "outcome": "traffic", "treatment": "eligible"}


def _panel():
    return pd.DataFrame([
        {"district": unit, "wave": wave, "traffic": trend * wave + 0.1 * wave ** 2 + (5.0 if treated and wave >= 7 else 0.0),
         "eligible": int(treated), "in_force": int(wave >= 7), "other_flag": int(unit == 92)}
        for unit, trend, treated in [(92, 4, False), (21, 2, True), (12, 1, False)]
        for wave in (1, 3, 5, 7, 9)])


@pytest.fixture(scope="module")
def fitted(tmp_path_factory):
    frame = _panel()
    project, run, data = _source_project(tmp_path_factory.mktemp("synthetic").resolve(), frame)
    target = {"run_id": run, "artifact_id": data, "node_ref": "stage:source"}
    indicators = {"treated_indicator_column": "eligible", "post_indicator_column": "in_force"}
    base = {"treated_unit": "21", "pre_periods": [1, 3, 5], "post_periods": [7, 9],
            "unit_column": "district", "time_column": "wave"}
    steps = [{"step_id": name, "operation_id": "synthetic_control.fit",
              "spec": {"input_mode": "typed", "column_bindings": {"outcomes": ["traffic"]}, "options": {**base, **extra}}}
             for name, extra in (("flagged", indicators), ("unflagged", {}))]
    draft = compile_workflow(workflow_id="synthetic", target=target, preconditions={"context_fingerprint": "panel"},
                             steps=steps, available_columns=list(frame.columns))
    state = WorkflowExecutor(project).execute(draft, build_workflow_step_executor(project, draft))
    assert state.status == "completed", state.to_dict()
    refs = {name: {"run_id": run, "artifact_id": state.steps[name].artifact_ids[0]} for name in ("flagged", "unflagged")}
    return project, api().source_receipt(project, target), refs


def _check(fitted, step, target):
    project, source, refs = fitted
    contract = {"scope": "question", "playbooks": [], "source": source, "target": target}
    return api().evaluate(project, contract, {"results": [refs[step]]})


def test_synthetic_control_answers_the_att_of_its_own_outcome_and_treatment(fitted):
    assert _check(fitted, "flagged", TARGET)["status"] == "requirements_met"


@pytest.mark.parametrize("step,change", [
    ("flagged", {"estimand": "ATE"}), ("flagged", {"estimand": "ATC"}),
    ("flagged", {"outcome": "wave"}), ("flagged", {"treatment": "other_flag"}), ("flagged", {"treatment": "in_force"}),
    ("unflagged", {}),
])
def test_it_answers_no_other_quantity_outcome_or_treatment(fitted, step, change):
    result = _check(fitted, step, {**TARGET, **change})
    assert "target:computed_estimand_not_bound" in result["missing"]


@pytest.mark.parametrize("change", [
    lambda draft: draft["steps"][0]["spec"]["options"].update(treated_indicator_column="other_flag"),
    lambda draft: draft["steps"][0].update(step_id="renamed"),
])
def test_a_changed_request_record_proves_nothing(fitted, change):
    project, _, _ = fitted
    path = project / "workbench/workflows/synthetic.plan.json"
    original = path.read_text()
    record = json.loads(original)
    change(record["draft"])
    try:
        path.write_text(json.dumps(record))
        for treatment in ("eligible", "other_flag"):
            assert _check(fitted, "flagged", {**TARGET, "treatment": treatment})["status"] == "partial"
        path.unlink()
        assert _check(fitted, "flagged", TARGET)["status"] == "partial"
    finally:
        path.write_text(original)


def test_every_declared_operation_exists_and_a_plain_coefficient_has_no_declaration():
    assert set(CAUSAL_ESTIMATES) <= set(WORKFLOW_STEP_SPEC_CONTRACTS)
    assert not {"model.genesis", "model.rerun", "model.custom", "synthetic_control.placebo"} & set(CAUSAL_ESTIMATES)


@pytest.mark.parametrize("text,column", [
    ("eligible", "eligible"), ("Reform (Eligible districts, wave 7 on)", None), ("the Eligible districts", "eligible"),
    ("eligibility", "eligibility"), ("a new rule", "a new rule"), ("eligible_later", "eligible_later"),
])
def test_a_described_treatment_is_bound_only_to_the_one_column_it_names(text, column):
    contract = {"target": {**TARGET, "treatment": text}}
    bound, changed = bind_target_columns(contract, ["district", "wave", "traffic", "eligible", "in_force", "a"])
    assert bound["target"]["treatment"] == (column or text)
    assert changed == ({text: column} if column not in (None, text) else {})


def test_a_description_never_makes_outcome_and_treatment_the_same_column():
    contract = {"target": {**TARGET, "treatment": "what traffic pays"}}
    assert bind_target_columns(contract, ["traffic", "eligible"]) == (contract, {})


def test_a_saved_plan_says_which_column_a_description_was_bound_to(tmp_path):
    output = _plan(tmp_path, {"target": {"estimand": "ATT", "outcome": "wage", "treatment": "being in the group"}},
                   request="Estimate the ATT of the programme on wage.")
    assert output.get("saved") is not False, output
    assert any("bound to the dataset column group" in note for note in output["workbench_notes"])


@pytest.mark.parametrize("text", [
    "We are estimating the ATE of the reform on wages. Should we control for tenure?",
    "The team is estimating the ATT of training on pay. Do we need to adjust for age? Answer yes or no.",
    "我们正在估计培训对工资的 ATE。是否需要控制工龄？",
])
def test_a_method_question_asks_for_no_estimate(text):
    assert requested_targets(text) == set()
    checked = api().enforce_request_scope({"status": "requirements_met", "missing": [], "scope": "question"}, text)
    assert checked["missing"] == []


@pytest.mark.parametrize("text", [
    "Estimate the ATE of the reform on wages. Should we control for tenure?",
    "We are estimating the ATE of the reform on wages. Should we control for tenure? Report the estimate.",
    "We are estimating the ATE of the reform on wages. What is it?",
    "We are estimating the ATE of the reform on wages. Should we control for tenure? How large is the effect?",
    "We are estimating the ATE of the reform on wages.",
    "We want the ATE of the reform on wages. Should we control for tenure?",
    "Should we report the ATE?",
    "What is the ATE, and should we control for tenure?",
    "我们正在估计培训对工资的 ATE。是否需要控制工龄？请给出估计值。",
    "请估计 ATE。要不要控制工龄？",
])
def test_an_estimate_that_was_asked_for_is_still_asked_for(text):
    assert requested_targets(text) == {"ATE"}
    checked = api().enforce_request_scope({"status": "requirements_met", "missing": [], "scope": "question"}, text)
    assert "target:requested_estimand_unbound" in checked["missing"]
