"""An executed finite contrast can still need a person's data dictionary."""
import pytest

from tests.test_agent_plan_preflight import _execute_tool, fixture
from tests.test_v192_agent_completion_discrete_change import test_manual_discrete_change_and_agent_completion as run_contrast
from workbench.agent.completion import partial_notice


QUESTION = "收入每增加 1 万元，拥有住房的概率变化多少？"


@pytest.mark.parametrize("question,labels,delta,clarify", [
    (QUESTION, {}, 10, True),
    (QUESTION, {"x1": "收入", "yb": "拥有住房"}, 10, True),
    (QUESTION, {"x1": "价格（千元）", "yb": "拥有住房"}, 10, False),
    (QUESTION, {"x1": "收入（千元）", "yb": "失业"}, 10, False),
    (QUESTION, {"x1": "收入（美元）", "yb": "拥有住房"}, 10, False),
    (QUESTION, {"x1": "收入（千元）", "yb": "拥有住房"}, 1, False),
    (QUESTION, {}, -10, False),
    (QUESTION, {}, 3, False),
    ("How much does the probability of yb change for a 3-unit increase in x2?", {}, 3, False),
])
def test_only_unresolved_column_meanings_prompt_for_clarification(fixture, question, labels, delta, clarify):
    run_contrast(fixture, question, labels, delta, False)
    check = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert check["status"] == "partial"
    assert check["missing"] == ["question:requested_probability_change"]
    notice = partial_notice(check, "zh")
    assert ("probability_change_clarification" in check) == clarify
    if clarify:
        assert "x1" in notice and "原始单位" in notice
        assert "回复「继续」" not in notice and "把回答对应" not in notice
        assert "confirm" in check["next_step"].lower()
        assert "continue" not in partial_notice(check, "en").lower()


def test_clarification_requires_an_executed_contrast_of_the_right_source_scale_and_sample(fixture):
    from dataclasses import replace
    from workbench.agent.completion import _Products
    from workbench.agent.completion_probability import missing_change
    from tests.test_agent_plan_preflight import SESSION

    run_contrast(fixture, QUESTION, {}, 10, False)
    plan = fixture.orchestrator.plan_store.current(SESSION)
    products = _Products(fixture.project_root)
    evidence = plan.completion_evidence
    def check(contract, refs):
        gap, clarification = missing_change(plan.task_requirements, contract, refs, products)
        assert gap and clarification is None

    check(plan.completion, {"results": []})
    check({**plan.completion, "source": {**plan.completion["source"], "sha256": "0" * 64}}, evidence)
    [ref] = evidence["results"]
    artifact = products.load(ref)
    for field, value in [("scale", "link"), ("nobs", 1), ("at", "mean"), ("operation", "margins")]:
        # Keep the same workflow receipt and vary just one result dimension at the reader boundary.
        result = {**artifact.payload["result"], field: value}
        products.cache[ref["run_id"], ref["artifact_id"]] = replace(
            artifact, payload={**artifact.payload, "result": result})
        check(plan.completion, evidence)
