"""What the Agent reads from a request: its language, and whether a saved plan is asked for."""
import pytest

from workbench.agent.completion import asks_for_saved_plan
from workbench.agent.turn_messages import detect_language


@pytest.mark.parametrize("text,language", [
    ("用 negative_binomial 拟合 defect_count ~ line_speed + humidity_pct + shift_supervisor", "zh"),
    ("请用 `inspect_project_model_coefficients` 看 model_3 的结果", "zh"),
    ("Compare the 早稻 and 晚稻 groups on yield", "en"),
    ("Does 坡度 matter?", "en"),
    ("fit the model", "en"),
    ("", "en"),
    (None, "en"),
])
def test_the_reply_language_follows_the_sentence_not_the_names_in_it(text, language):
    assert detect_language(text) == language


@pytest.mark.parametrize("text", [
    "把坡度对产量的分位数回归写进方案，等我看过再跑。",
    "先拟一份计划，别急着执行。",
    "整理成一个分析计划，我明天确认。",
    "Draft a plan for the survival model and wait until I approve it.",
    "Put the two regressions into a plan; don't run them yet.",
    "Write this up as an analysis plan and stop there.",
])
def test_a_request_for_a_plan_is_read_in_other_words(text):
    assert asks_for_saved_plan(text)


@pytest.mark.parametrize("text", [
    "五年计划期间的投资增长率是多少？",
    "Regress churn on plan_fee and tenure.",
    "你存了几个计划？",
    "Did you save a plan?",
    "不用写计划，直接跑。",
    "按计划执行。",
    "What does the plan contain?",
])
def test_a_plan_that_is_mentioned_asked_about_or_refused_is_not_one(text):
    assert not asks_for_saved_plan(text)
