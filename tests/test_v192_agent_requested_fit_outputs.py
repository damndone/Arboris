"""Do not let an approved fit claim independently requested uncertainty, checks, or report."""

import numpy as np
import pandas as pd
import pytest

from tests import test_read_only_analysis as sample
from tests.test_v192_agent_completion_plan_obligations import SESSION, approve, call, confirm, execute, runtime_for, step
from workbench.agent.delivery import delivery_check
from workbench.agent.requested_fit_outputs import requested_fit_outputs


@pytest.mark.parametrize("text,expected", [
    ("Estimate the return to schooling. Give its confidence interval, diagnostics, a robustness check and a short report.",
     {"interval", "diagnostics", "robustness", "report"}),
    ("请估计培训对生产率的作用，给出置信区间、诊断、稳健性检验，并撰写简短报告。", {"interval", "diagnostics", "robustness", "report"}),
    ("Fit a regression with robust standard errors.", set()),
    ("What is the return? Fit the regression with a robustness check.", {"robustness"}),
    ("如何解读以前的报告？请拟合新回归并做稳健性检验。", {"robustness"}),
    ("Explain the saved fit and its robustness checks.", set()),
    ("如何解读已保存的回归结果和稳健性检验？", set()),
    ("Fit a regression and give a 90% confidence interval, without a robustness check.", {"interval@90"}),
])
def test_bind_deliverables_to_an_actual_request_for_new_estimation(text, expected):
    assert set(requested_fit_outputs(text)) == expected


@pytest.mark.parametrize("alternative,missing", [("alias", True), ("adjusted", False)])
def test_focused_model_receipts_distinguish_changed_design_and_recorded_interval(tmp_path, monkeypatch, alternative, missing):
    rng = np.random.default_rng(9)
    x, control, noise = rng.normal(size=(3, 80))
    frame = pd.DataFrame({"x": x, "alias": 3*x-10, "control": control, "y": x + 2*control + noise})
    monkeypatch.setattr(sample, "_frame", lambda: frame)
    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "auto"
    question = "Estimate the effect of x. Give the 95% confidence interval, diagnostics, a robustness check and a short report."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question, "command_id": "user"})
    operation = {"step_id": "fit", "operation_id": "model.genesis", "spec": {"model_family": "ols", "covariance": "robust",
        "branches": [{"branch_id": "primary", "outcome": "y", "predictors": ["x"]},
                     {"branch_id": "alternative", "outcome": "y", "predictors": ["alias"] if missing else ["x","control"]}]}}
    requirement = {"id": "fit", "covers": [{"criterion_index": 0}, {"step_id": "fit", "output_index": 0}], "operation": operation}
    draft = call(runtime, "update_plan", {"question": question, "steps": [step("fit", "model.genesis", "Fitted model")],
        "criteria": ["Estimate effect"], "completion": {"scope": "question", "playbooks": [],
        "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}, "requirements": [requirement]}})
    assert set(draft["uncovered_requested_outputs"]) == ({"report", "robustness"} if missing else {"report"})
    approve(runtime, draft["plan"]["version"])
    confirm(runtime, execute(runtime, operation)["proposal"])
    plan = runtime.orchestrator.plan_store.current(SESSION)
    check = delivery_check(runtime.project_root, plan, session_id=SESSION)
    assert check["status"] == "partial" and check["scientific_validity"] == "not_certified"
    assert set(check["missing"]) == ({"requested_fit:report", "requested_fit:robustness"} if missing else {"requested_fit:report"})
    assert check["recovery_action"] == "inspect_and_repair"
    assert "update_plan" in check["next_step"]
    from workbench.agent.recovery import prepare_completion_recovery
    from types import SimpleNamespace
    payload = {"completion_check": check, "stop_reason": "stop"}
    assert not prepare_completion_recovery(SimpleNamespace(_has_step_left=lambda: False), payload, None)
    core = SimpleNamespace(_has_step_left=lambda: True, _user_text="Change the chart and continue the research.")
    assert not prepare_completion_recovery(core, payload, None)
    if not missing:
        report = {"step_id": "summary", "operation_id": "report.compose",
                  "spec": {"required_steps": ["fit"], "formats": ["html"]}}
        amended = call(runtime, "update_plan", {"question": question, "steps": [
            step("fit", "model.genesis", "Fitted model"), {**step("summary", "report.compose", "Written report"), "depends_on": ["fit"]}],
            "criteria": [*plan.criteria, "Write the findings"], "completion": {**plan.completion, "requirements": [
                *plan.completion["requirements"], {"id": "summary", "operation": report,
                "covers": [{"criterion_index": 1}, {"step_id": "summary", "output_index": 0}]}]}})
        draft = runtime.orchestrator.plan_store.current(SESSION)
        assert amended["requires_confirmation"] and draft.plan_id != plan.plan_id and draft.approved_version is None
        assert [s.status for s in draft.steps] == ["done", "pending"]



def test_followup_constraints_belong_to_the_current_research_request(tmp_path):
    from workbench.agent.task_requirements import RequirementBinder
    runtime = runtime_for(tmp_path)
    binder = RequirementBinder(runtime.repository)
    def bind(text, prior):
        runtime.repository.append(SESSION, "message", {"role": "user", "content": text, "command_id": text})
        return binder.bind(SESSION, prior)
    first = bind("Fit a regression with diagnostics and a short report.", None)
    continued = bind("Continue.", first)
    assert continued["fit_outputs"] == ["diagnostics", "report"]
    added = bind("Also include a robustness check.", continued)
    assert added["fit_outputs"] == ["diagnostics", "report", "robustness"]
    assert bind("Only change the chart title.", added)["fit_outputs"] == []
    assert first["fit_outputs"] == ["diagnostics", "report"]
