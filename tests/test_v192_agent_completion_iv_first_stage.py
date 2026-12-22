import json

import pytest

from workbench.agent.numeric_grounding import check
from workbench.agent.completion_iv_claims import corrected_first_stage, first_stage_conflict


def messages(test="wald_chi2", distribution="chi2(1)"):
    target = {"owner_run_id": "r", "op_node_id": "model:iv"}
    packet = {"operation_target": target, "node_summary": {"params": {"model_type": "iv_2sls"}}}
    diagnostic = {"first_stage_statistic": 30.42, "first_stage_f": 30.42 if test == "partial_f" else None, "test": test, "reference_distribution": distribution,
                  "strength_certified": False, "verdict": "unassessed" if test == "wald_chi2" else "caution"}
    output = {**target, "result_summary": {"checks": [{"check_id": "iv.first_stage_strength", "evidence": diagnostic}]}}
    return [{"role": "system", "name": "workbench_context", "content": "Workbench\n" + json.dumps(packet)},
            {"role": "user", "content": "Interpret the first stage."},
            {"role": "tool", "name": "inspect_result_summary", "content": json.dumps({"ok": True, "output": output})}]


def test_saved_reference_distribution_controls_the_first_stage_interpretation():
    saved = messages()
    assert check("第一阶段 F = 30.42。", saved)
    assert check("| Wald χ² | 30.42 | 对应单一工具变量的第一阶段 F 统计量 |", saved)
    assert check("First-stage Wald χ² = 30.42 exceeds 10, so the instrument is strong.", saved)
    assert not check("Wald χ² = 30.42. F=10 does not apply. Instrument strength is not certified.", saved)
    assert not check("第一阶段 Wald χ² = 30.42，没有提供 F 统计量。", saved)
    assert not check("First-stage F = 30.42.", messages("partial_f", "F(1,300)"))
    old_chat = {**saved[-1], "name": "read_project_conversation"}
    assert check("第一阶段 F = 30.42。", [*saved[:-1], old_chat])


def test_wrong_check_owner_cannot_supply_the_selected_models_f():
    selected = messages()
    other = json.loads(messages("partial_f", "F(1,300)")[-1]["content"])
    other["output"]["owner_run_id"] = "other"
    finding, = check("第一阶段 F = 30.42。", [*selected[:-1], {**selected[-1], "content": json.dumps(other)}])
    assert "inspect_result_summary" in finding.closest[0]
    assert not check("第一阶段 F=10 的阈值不适用。", selected)


def test_first_stage_table_binds_the_statistic_to_its_numeric_cell():
    saved = messages()
    for table in (
        "| 第一阶段 F 统计量 | 30.42 |",
        "| First-stage F | 30.42 |",
        "| Model | First-stage F | Wald χ² |\n|---|---:|---:|\n| IV | 30.42 | — |",
        "First-stage diagnostics\n\n| F | p |\n|---:|---:|\n| 30.42 | — |",
        "| Stage | F |\n|---|---:|\n| 第一阶段 | 30.42 |",
    ):
        assert check(table, saved), table
        assert not check(table, messages("partial_f", "F(1,300)")), table
    for table in (
        "| Model | First-stage F | Wald χ² |\n|---|---:|---:|\n| IV | — | 30.42 |",
        "| 第一阶段 F 统计量 | 未报告 |\n| Wald χ² | 30.42 |",
        "| First-stage F threshold | 10 |",
        "| Test | Conventional threshold |\n|---|---:|\n| First-stage F | 10 |",
        "| Full model F | 30.42 |",
        "| Model | F |\n|---|---:|\n| outcome | 30.42 |",
    ):
        assert first_stage_conflict(table, saved) is None, table


def test_exhausted_publication_uses_the_registered_diagnostic_or_withholds_the_statistic():
    saved = messages()
    source = json.loads(saved[-1]["content"])
    source["output"]["result_summary"]["iv_diagnostics"] = {
        "status": "available", "identification": "just", "source": {"model_id": "iv", "run_id": "r"},
        "weak_instruments": {**source["output"]["result_summary"]["checks"][0]["evidence"],
                             "first_stage_f": None, "threshold": None, "caution_threshold": None}}
    saved[-1] = {**saved[-1], "content": json.dumps(source)}
    comparison = "| Model | OLS | IV |\n|---|---|---|\n| Outcome | wages | wages |"
    invalid = "## Comparison\n\n" + comparison + "\n\n## Diagnostic\n\n| First-stage F | 30.42 |"
    output, missing = corrected_first_stage(invalid, saved, "en")
    assert not missing and comparison in output and "| First-stage F |" not in output
    assert all(x in output for x in ("Wald χ²(1) = 30.420000", "No first-stage F", "threshold", "exactly identified"))
    assert not check(output, saved)
    unavailable, missing = corrected_first_stage(invalid, saved[:-1], "en")
    assert missing and "could not be verified" in unavailable and "30.42" not in unavailable and comparison in unavailable
    assert corrected_first_stage(invalid, messages("partial_f", "F(1,300)"), "en") is None


def _with_effective_f(saved):
    source = json.loads(saved[-1]["content"])
    source["output"]["result_summary"]["checks"][0]["evidence"]["effective_f"] = 30.42
    return [*saved[:-1], {**saved[-1], "content": json.dumps(source)}]


def test_a_reported_effective_f_lets_the_first_stage_f_be_named_but_not_certified():
    """Live NVIDIA check, 2026-12-19: asked for the first-stage F of a robust one-instrument IV, the Agent had
    only Wald χ²(1) and said no F was available, although that statistic is the effective F."""
    saved = _with_effective_f(messages())

    assert not check("第一阶段 F = 30.42。", saved)
    assert not check("| First-stage F | 30.42 |", saved)
    assert check("First-stage F = 30.42 exceeds 10, so the instrument is strong.", saved)


def test_exhausted_publication_states_the_effective_f_when_it_is_registered():
    saved = _with_effective_f(messages())
    output, missing = corrected_first_stage("First-stage F = 30.42 exceeds 10, so the instrument is strong.",
                                            saved, "en")

    assert not missing and "effective F = 30.420000" in output and "uncertified" in output
    assert not check(output, saved)


LIVE_RUN = "20261219_084315_916224_8b1e1ecc"
LIVE_CLAIM = ("### 第一阶段 F 统计量\n- **有效 F 统计量（effective F）**：**123.31**\n\n"
              "**F = 123.31 远大于常用的 10 阈值**（Staiger-Stock 经验法则），说明 `dist` 作为 `educ` 的工具变量具有"
              "**很强的相关性**，**不存在弱工具变量问题**。")


def _iv_model(run_id, *, effective=123.30750510809328, test="wald_chi2", verdict="unassessed", first_stage_f=None):
    weak = {"first_stage_statistic": 123.30750510809328, "effective_f": effective, "test": test,
            "covariance": "robust", "reference_distribution": "chi2(1)", "verdict": verdict,
            "first_stage_f": first_stage_f, "threshold": None, "caution_threshold": None, "strength_certified": False}
    return {"run_id": run_id, "model_id": "iv_2sls_1", "model_type": "iv_2sls",
            "iv_diagnostics": {"status": "available", "identification": "just",
                               "source": {"run_id": run_id, "model_id": "iv_2sls_1"}, "weak_instruments": weak}}


def _project_outcome(*models):
    steps = [{"step_id": "iv_2sls", "operation_id": "model.genesis", "status": "completed",
              "model_estimates": {"models": list(models)}}]
    content = ("The person confirmed proposal p (operation.multi_step), and the Workbench executed it: status completed.\n"
               "Results (the same public view inspect_operation_artifact serves): " + json.dumps(steps))
    return [{"role": "user", "content": "报告第一阶段 F 统计量，并说明工具强度。"},
            {"role": "system", "name": "workbench_operation_result", "content": content}]


def test_a_project_conversation_strength_claim_is_checked_against_the_model_it_was_given():
    """Live NVIDIA check, 2026-12-19: in a whole-project conversation the Agent read the diagnostic from the
    confirmed operation's result and wrote that F far above 10 means no weak-instrument problem; no check ran."""
    finding, = check(LIVE_CLAIM, _project_outcome(_iv_model(LIVE_RUN)))

    assert "not calibrated" in finding.closest[0] and "123.308" in finding.closest[0]


def test_a_project_conversation_may_name_the_effective_f_and_decline_a_strength_verdict():
    given = _project_outcome(_iv_model(LIVE_RUN))

    assert not check("第一阶段有效 F = 123.31（稳健 Wald χ²(1)）。", given)
    assert not check("有效 F = 123.31，但 10 的经验阈值不适用于稳健协方差，不能据此说不存在弱工具变量问题。", given)
    assert not check("F = 123.31 is large, but it cannot establish that the instrument is strong here.", given)


def test_a_strength_claim_binds_to_the_run_it_names_among_several_models():
    calibrated = _iv_model("20261219_000000_000000_aaaaaaaa", test="partial_f", verdict="strong",
                           first_stage_f=123.30750510809328)
    given = _project_outcome(calibrated, _iv_model(LIVE_RUN))

    assert check("8b1e1ecc：F = 123.31 远大于 10，不存在弱工具变量问题。", given)
    assert not check("aaaaaaaa：F = 123.31 远大于 10，不存在弱工具变量问题。", given)


def test_exhausted_project_publication_replaces_the_strength_claim_with_the_registered_effective_f():
    given = _project_outcome(_iv_model(LIVE_RUN))
    output, missing = corrected_first_stage(LIVE_CLAIM, given, "zh")

    assert not missing and "有效 F" in output and "123.307505" in output and "工具强度未认证" in output
    assert "不存在弱工具变量问题" not in output
    assert not check(output, given)


def test_describing_a_benchmark_is_not_a_strength_verdict_but_dismissing_it_still_is():
    given = _project_outcome(_iv_model(LIVE_RUN))

    assert not check("Stock-Yogo 强工具阈值 10 是在同方差下推导的；有效 F = 123.31。", given)
    assert not check("A strong instrument needs a calibrated benchmark; the effective F is 123.31.", given)
    assert check("10 的阈值不适用，但工具强度未认证也无妨，工具变量很强。", given)
    assert check("10 的阈值不适用于稳健协方差，但 F = 123.31 远大于 104.7，不存在弱工具变量问题。", given)


def test_asking_whether_the_instrument_is_strong_is_not_a_verdict():
    given = _project_outcome(_iv_model(LIVE_RUN))

    assert not check("有效 F = 123.31；是否为强工具取决于协方差下的临界值。", given)
    assert not check("The effective F is 123.31; whether the instrument is strong needs a calibrated benchmark.", given)


SECOND_LIVE_CLAIMS = (
    "1. **Wald χ² = 123.31 远大于常规弱工具阈值**（如 F > 10 或单工具变量时 χ² > 10），说明相关性极强。",
    "在单一工具变量、恰好识别、稳健标准误的设定下，123.31 这个数值本身已足以排除“弱工具”担忧。",
    "第一阶段联合 Wald 检验 χ²(1)=123.31，工具相关性极强，弱工具风险可忽略。",
    "The Wald statistic of 123.31 is well above the Stock-Yogo critical value.",
    "With 123.31, a weak-instrument problem is ruled out.",
)


@pytest.mark.parametrize("claim", SECOND_LIVE_CLAIMS)
def test_comparing_to_a_strength_benchmark_or_dismissing_weak_instruments_is_a_strength_claim(claim):
    """Second live NVIDIA turn, 2026-12-19: new wording of the same uncertified strength verdict."""
    assert check(claim, _project_outcome(_iv_model(LIVE_RUN)))


@pytest.mark.parametrize("statement", (
    "Wald χ²(1) = 123.31 超过 5% 临界值 3.84，拒绝第一阶段系数为零。",
    "系统不自动给出弱工具判定阈值，也没有弱工具认证。",
    "有效 F = 123.31 大于 10，但该阈值不适用于稳健协方差，弱工具强度未认证。",
    "无法排除弱工具问题：10 与 104.7 的基准未对稳健协方差校准。",
    "The joint Wald test rejects zero first-stage coefficients; weak-instrument robustness needs the Anderson-Rubin set.",
))
def test_relevance_and_hedged_benchmark_statements_are_not_strength_claims(statement):
    assert first_stage_conflict(statement, _project_outcome(_iv_model(LIVE_RUN))) is None


THIRD_LIVE_REPLY = """2SLS 分析已完成。以下是关键结果：

### 第一阶段工具变量强度检验
- **Wald χ² 统计量**: 123.31（自由度 = 1）
- **参考分布**: χ²(1)
- **判定**: 远大于常规弱工具变量阈值（F > 10 / χ² > 10）

### 二阶段估计结果
| 变量 | 系数 | 标准误 | p 值 |
|------|------|--------|------|
| **educ** (内生变量) | **0.463** | 0.099 | < 0.001 |

- **内生性检验（Wooldridge 回归检验）**: χ² = 276.58, p < 0.001 —— **强烈拒绝 educ 外生性**，支持使用 IV

## 中文结论：工具变量强度判断

**dist（离大学距离）作为 educ 的工具变量，通过强度检验，不存在弱工具变量问题。**

- 第一阶段 Wald χ² = 123.31 远超 Stock-Yogo 常用阈值（F > 10），说明 **dist 对 educ 有很强的解释力**。
- 这满足了工具变量的**相关性**条件（relevance）：距离大学越远，受教育年限显著降低。
- **注意**：恰好识别模型无法从数据中检验**排他性限制**（exclusion restriction）。这需要依据经济学理论与制度背景来论证。
"""


def test_exhausted_publication_replaces_only_the_conflicting_sentences():
    """Third live NVIDIA turn, 2026-12-19: the rewrite dropped the whole conclusion section, and with it the
    exclusion-restriction caveat. Only the sentences that state strength are replaced."""
    given = _project_outcome(_iv_model(LIVE_RUN))
    output, missing = corrected_first_stage(THIRD_LIVE_REPLY, given, "zh")

    assert not missing and output.count("工具强度未认证") == 1
    for kept in ("Wald χ² 统计量**: 123.31", "## 中文结论", "排他性限制", "相关性**条件", "| **educ** (内生变量)",
                 "强烈拒绝 educ 外生性", "2SLS 分析已完成"):
        assert kept in output
    for dropped in ("远大于", "远超", "不存在弱工具变量问题", "很强的解释力"):
        assert dropped not in output
    assert output.index("参考分布") < output.index("工具强度未认证") < output.index("### 二阶段估计结果")
    assert not [line for line in output.splitlines() if line.strip() in {"**", "-", "- **"}]
    assert first_stage_conflict(output, given) is None


def test_a_claim_inside_a_sentence_run_keeps_the_sentences_around_it():
    reply = "The effective F is 123.31. It is well above the Stock-Yogo critical value. Exclusion cannot be tested."
    output, _ = corrected_first_stage(reply, _project_outcome(_iv_model(LIVE_RUN)), "en")

    assert output.startswith("The effective F is 123.31.") and output.endswith("Exclusion cannot be tested.")
    assert "Stock-Yogo" not in output and "Instrument strength is uncertified." in output


def test_without_a_verified_receipt_every_section_naming_the_first_stage_is_withheld():
    unverifiable = messages()[:-1] + [{"role": "tool", "name": "inspect_result_summary", "content": json.dumps(
        {"ok": True, "output": {"owner_run_id": "r", "op_node_id": "model:iv", "result_summary": {}}})}]
    reply = "## 第一阶段\n第一阶段 F = 30.42，工具很强。\n- Wald 30.42\n\n## 二阶段\neduc 系数 0.46。"
    output, missing = corrected_first_stage(reply, unverifiable, "zh")

    assert missing and "30.42" not in output and "第一阶段诊断缺少可核实的所选模型回执。" in output
    assert output.endswith("## 二阶段\neduc 系数 0.46。")
