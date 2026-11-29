"""Public plan repair, completion and human revision with real binary fits."""
import pandas as pd
import pytest

from tests.test_agent_completion_outcome_real_fits import _execute
from tests.test_agent_plan_preflight import SESSION, _execute_tool, fixture
from workbench.agent.plan_control import PlanControl
from workbench.orchestrator import run_workflow


@pytest.mark.parametrize("question,requires_finite", [
    ("我要一张表和一段话说明收入每增加 1 万元，拥有住房的概率变化多少。请完成。", True),
    ("How much does the probability of default change for a 3-unit increase in leverage?", True),
    ("Report the average marginal effect of income_k on the probability scale.", False),
])
def test_a_repaired_fit_alone_cannot_close_the_original_question(fixture, question, requires_finite):
    root = fixture.project_root
    data = pd.read_csv(root / "runs" / fixture.run_id / "data.csv")
    data.rename(columns={"event": "owns_home", "wage": "income_k", "period": "age"})[
        ["owns_home", "income_k", "age"]].to_csv(root / "binary.csv", index=False)
    fit = run_workflow(root, [root / "binary.csv"], mode="auto",
                       model_type="logit", y="owns_home", x=["income_k", "age"])
    assert fit["status"] == "completed"
    run_id = fit["run_id"]
    source = {"run_id": run_id, "artifact_id": "cleaned_dataset"}
    model = {"run_id": run_id, "artifact_id": "logit_1"}
    contract = {"scope": "question", "playbooks": [], "source": source}

    def update(**args):
        reply = _execute_tool(fixture, "update_plan", args)
        assert reply.ok, reply
        return reply.output

    def inspect():
        reply = _execute_tool(fixture, "inspect_analysis_completion", {})
        assert reply.ok, reply
        return reply.output

    fixture.repository.append(SESSION, "message", {"role": "user", "content": question})
    assert not update(question=question, steps=[{"step_id": "effect", "title": "Compute requested change",
                                                 "operation_ids": ["calculate"]}])["saved"]
    assert update(question="Fit the binary outcome.", steps=[{"step_id": "fit", "title": "Fit",
                  "operation_ids": ["model.rerun"]}], completion=contract, completion_evidence={"results": [model]})["saved"]
    gap = "question:requested_probability_change"
    assert gap in inspect()["missing"]

    def bind_margins(variable):
        state = _execute(root, contract, "registered-margins-" + variable, [
            {"step_id": "effect", "operation_id": "postestimation.margins",
             "spec": {"model_ref": "model:logit_1", "variables": [variable]}}])
        ref = {"run_id": run_id, "artifact_id": state.steps["effect"].artifact_ids[0]}
        assert update(completion_evidence={"results": [ref]})["saved"]
        return inspect()

    assert gap in bind_margins("age")["missing"]
    checked = bind_margins("income_k")
    assert checked["status"] == ("partial" if requires_finite else "requirements_met")
    if requires_finite:
        assert gap in checked["missing"] and "finite" in checked["next_step"]

    plan = fixture.orchestrator.plan_store.current(SESSION)
    PlanControl(root, fixture.repository, SESSION).revise(plan.version, {"question": "Report fitted coefficients only."})
    assert update(completion_evidence={"results": [model]})["saved"]
    assert inspect()["status"] == "requirements_met"


@pytest.mark.parametrize("text", [
    "Report the coefficient for income_k.",
    'Translate “收入每增加 2 元，生病的概率变化多少”。',
    'Explain the term "average marginal effect".',
    "Do not report the average marginal effect of leverage on the probability scale.",
])
def test_no_bound_comparison_for_a_different_request(text):
    from workbench.agent.completion_probability import requested_change
    from workbench.agent.task_requirements import _QUOTED_TEXT
    assert requested_change(text, unquoted=_QUOTED_TEXT.sub(' ', text)) is None
