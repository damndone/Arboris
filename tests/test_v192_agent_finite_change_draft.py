"""A finite response change remains distinct from a local derivative in an editable plan."""
import pytest

from tests.test_agent_plan_preflight import SESSION, _execute_tool, fixture

FINITE = "How much does the probability of yb change for a 3-unit increase in x1?"
MARGINS = "postestimation.margins"
CONTRAST = "postestimation.discrete_change"


@pytest.mark.parametrize("question,operations,warn", [
    (FINITE, [MARGINS], True),
    (FINITE, [MARGINS, CONTRAST], False),
    ("Estimate the average marginal effect of x1 on the probability scale.", [MARGINS], False),
    ("Describe the data.", [MARGINS], False),
])
def test_ask_draft_guidance_uses_the_persons_quantity(fixture, question, operations, warn):
    fixture.orchestrator.execution_mode = "ask"
    fixture.repository.append(SESSION, "message", {"role": "user", "content": question, "command_id": "initial"})
    saved = _execute_tool(fixture, "update_plan", {"question": "Estimate an average derivative.",
        "steps": [{"step_id": "estimate", "title": "Effects", "operation_ids": operations}]}).output
    assert saved["saved"] and saved["plan"]["steps"][0]["operation_ids"] == operations
    advice = saved.get("method_guidance")
    assert bool(advice) == warn
    if warn:
        assert advice["step_ids"] == ["estimate"] and advice["operation_id"] == CONTRAST
        assert advice["requested_changes"] == saved["plan"]["task_requirements"]["probability_changes"]
        assert "unit" in advice["message"] and "operation.multi_step" in advice["message"]
