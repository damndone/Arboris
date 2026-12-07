"""A reply that says the report exists is a delivery claim, whatever its shape.

Recorded phrasing, 2026-12-07: 126 assistant replies across the recorded rounds
announced the deliverable this way and reached no claim check, because the only
recognised wording was the analysis's own ("分析已完成"). The interrogative and
descriptive present-passive forms are not claims and stay out.
"""
import pytest

from workbench.agent.completion import claims_completion


@pytest.mark.parametrize('content', [
    '所有要求的分析步骤已执行完毕，报告已生成。',
    '报告已保存到主模型运行 (20261206_173916_477320_41785816) 的 revision 2。',
    '工作流报告已输出（`report_html`）。',
    '报告文件已生成，包含全部关键结果。',
    '完整报告已生成（HTML/PDF/XLSX），关联 artifact：`workflow_report_workflow_oprec_a54a71d1`。',
    'A full HTML report has been generated (workflow_oprec_93bd8ffa68eb11a1fce35e66).',
    'The deliverable was saved.',
])
def test_a_report_announcement_is_a_delivery_claim(content):
    assert claims_completion(content)


@pytest.mark.parametrize('content', [
    'The report is generated from the step results, so read those results instead.',
    'Now let me check if the report was generated and get its content.',
    '检查报告是否已生成。',
    '',
])
def test_prose_about_a_report_is_not_a_delivery_claim(content):
    assert not claims_completion(content)


def test_the_analysis_wording_still_claims():
    assert claims_completion('分析已完成。')
