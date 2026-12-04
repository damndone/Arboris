"""Exercise publication through the same Agent path that formerly only reported saved work."""
import asyncio

import pytest

from tests.test_agent_plan_preflight import SESSION
from tests.test_read_only_analysis import _explore, _t_test
from tests.test_v192_agent_completion_plan_obligations import execute, research
from workbench.agent.model import ModelStreamEvent


class SavedReceipt:
    text = "The group comparison and the regional counts are saved."

    async def stream(self, request):
        yield ModelStreamEvent.text_delta(request.request_id, self.text)
        yield ModelStreamEvent.done(request.request_id)


@pytest.mark.parametrize("draft", [SavedReceipt.text, "共 60 行，结果已保存。"])
def test_approved_counts_and_comparison_reach_the_answer_only_for_the_current_question(research, draft):
    runtime, _ = research
    execute(runtime, _explore("counts", "region"))
    execute(runtime, _t_test("group_test"))
    _, agent = runtime.orchestrator._chain("chain-a")
    agent.adapter = SavedReceipt()
    agent.adapter.text = draft
    question = runtime.orchestrator.plan_store.current(SESSION).question
    answer = asyncio.run(agent.prompt(question))
    for value in ("south", "23", "west", "21", "north", "16", "b − a", "2.676", "1.22e-6", "2.43e-6"):
        assert value in answer
    assert "样本数" in answer and answer.startswith("按 region")
    assert answer.count(draft) == 1
    later = asyncio.run(agent.prompt("请说明电子表格应当如何命名。"))
    assert "south" not in later and "2.676" not in later


def test_private_column_prevents_the_result_appendix_and_tool_output_has_no_local_answer(research):
    from tests.test_v192_agent_completion_plan_obligations import call
    from workbench.egress import EgressPolicy, save_policy

    runtime, _ = research
    execute(runtime, _explore("counts", "region"))
    execute(runtime, _t_test("group_test"))
    save_policy(runtime.project_root, EgressPolicy(columns={"region": "restricted"}))
    _, agent = runtime.orchestrator._chain("chain-a")
    agent.adapter = SavedReceipt()
    question = runtime.orchestrator.plan_store.current(SESSION).question
    answer = asyncio.run(agent.prompt(question))
    assert "south" not in answer and "2.676" not in answer
    assert "approved_result_answer" not in call(runtime, "inspect_analysis_completion", {})


def test_public_categories_are_escaped_and_local_numbers_do_not_round_tiny_p_values_to_zero():
    from workbench.agent.completion_approved_answers import _label, _number

    assert _label("市场（A/B）50%") == "市场（A/B）50%"
    assert "<" not in _label("<img>")
    assert _label("[link](x)") == r"\[link\](x)"
    assert _number(1.2156136749290078e-06) == "1.22e-6"


def test_another_registered_test_uses_its_own_saved_medians(tmp_path):
    from tests.test_v192_agent_completion_plan_obligations import approve, call, runtime_for, step

    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "auto"
    question = "Compare wages between the groups using a rank test and give the medians."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    operation = {**_t_test("rank"), "operation_id": "test.nonparametric"}
    requirement = {"id": "rank_result", "covers": [{"step_id": "rank", "output_index": 0}], "operation": operation}
    plan = call(runtime, "update_plan", {"question": question, "steps": [step("rank", operation["operation_id"], "Rank test")],
        "completion": {"scope": "question", "playbooks": [], "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id},
                       "requirements": [requirement]}})
    approve(runtime, plan["plan"]["version"])
    assert execute(runtime, operation)["executed"]
    _, agent = runtime.orchestrator._chain("chain-a")
    agent.adapter = SavedReceipt()
    answer = asyncio.run(agent.prompt(question))
    assert "mann whitney u" in answer and "Median wage" in answer and "b − a" in answer
    assert "Mean wage" not in answer
