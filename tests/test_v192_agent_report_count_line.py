"""A sample-size refusal quotes the line that wrote a count (2026-12-06).

In the dev18 cs_hetero task the Agent bound its sample size with a model/nobs marker six times while the refusal
was caused by another line, "剔除 ... 25 个观测", which it never changed.
"""
from workbench.agent.numeric_grounding import report_sample_size_literal
from workbench.services.manual_report_text import agent_sample_size_error

EXCLUDED = "剔除 Cook's D > 0.0067 的 25 个观测（4.2%）后重估："


def test_refusal_quotes_the_line_that_writes_a_count():
    issue = agent_sample_size_error("", "- 样本量：[[v:f_1]]\n" + EXCLUDED, {}, "run", {}, require_model_id=False)
    assert f'"{EXCLUDED}"' in issue and "model/nobs value marker" in issue


def test_no_count_line_means_no_quote():
    assert report_sample_size_literal("- 观测/参数 = 150，充分\n- 样本量：") is None
    assert report_sample_size_literal("x" * 200 + " 25 个观测").endswith("...")
