"""Unknown operations in a draft must lead back to the person's requested quantity."""
import pytest

from tests.test_agent_plan_preflight import _execute_tool, fixture


@pytest.mark.parametrize(("question", "criteria", "step"), [
    ("我要一张表和一段话说明收入每增加 1 万元，拥有住房的概率变化多少。请完成。",
     ["Logit 模型拟合二元结局 owns_home", "计算 income_k 的平均边际效应 (AME)", "将边际效应从千元单位换算为万元单位"],
     {"step_id": "compute_ame", "title": "计算平均边际效应并换算单位", "operation_ids": ["calculate"],
      "depends_on": ["fit_logit"], "expected_outputs": ["ame_per_10k", "ame_ci"]}),
    ("Report the observed regional event rates and their difference in percentage points.",
     ["Compare the regional event rates."],
     {"step_id": "compare_rates", "title": "Compare the groups", "operation_ids": ["calculate"]}),
])
def test_repair_of_unknown_operation_preserves_requested_output_without_locking_a_rejected_draft(
    fixture, question, criteria, step
):
    steps = [{"step_id": "fit_logit", "title": "Fit Logit", "operation_ids": ["model.rerun"]}, step]
    reply = _execute_tool(fixture, "update_plan", {"question": question, "criteria": criteria, "steps": steps})
    assert reply.ok and not reply.output["saved"] and step["step_id"] in reply.output["error"]
    advice = reply.output["error"]
    assert "original user request" in advice and "comparison increment" in advice
    assert "inspect_operation_contract" in advice and "unsupported" in advice
    if step["step_id"] == "compare_rates":
        # A reasonable correction discards the Agent's unnecessary fit, then
        # uses a registered comparison that actually answers this neighbour.
        revised = _execute_tool(fixture, "update_plan", {"question": question, "criteria": criteria,
            "steps": [step | {"operation_ids": ["test.proportions"]}]})
        assert revised.ok and revised.output["saved"], revised.output
        assert revised.output["plan"]["steps"][0]["operation_ids"] == ["test.proportions"]
        assert not fixture.orchestrator.operation_store.list_records()
