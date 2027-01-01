import json

from workbench.agent.numeric_grounding import check


def _given(*extra):
    models = {"models": [{"run_id": "r", "model_id": "iv_2sls_1", "coefficients": [
        {"term": "educ", "estimate": 0.46325809446804433, "std_error": 0.09892555487054976, "p_value": 3e-06,
         "ci_lower": 0.26936756977112586, "ci_upper": 0.6571486191649628},
        {"term": "momeduc", "estimate": 0.07384592105933574, "std_error": 0.08853525344134053, "p_value": 0.404233,
         "ci_lower": -0.09967998704781758, "ci_upper": 0.24737182916648906}]}]}
    return [{"role": "user", "content": "比较 OLS 和 2SLS。"},
            {"role": "tool", "name": "inspect_project_model_coefficients", "content": json.dumps({"ok": True, "output": models})},
            *extra]


def test_a_term_row_number_from_another_term_is_flagged():
    """Live NVIDIA, 2026-12-19: an OLS educ coefficient of "~0.07–0.10" was invented (no OLS model was read).
    0.07 rounds to momeduc's estimate, so the conversation-wide check passed it; 0.10 is a valid rounding of
    educ's own standard error and stays allowed."""
    reply = "| 指标 | OLS | 2SLS |\n|---|---|---|\n| educ 系数 | ~0.07–0.10（典型 OLS 回报率） | **0.463**（显著更大） |"

    flagged = {finding.text for finding in check(reply, _given())}

    assert "educ: 0.07" in flagged and "educ: 0.10" not in flagged and not any("0.463" in text for text in flagged)


def test_term_rows_with_the_terms_own_statistics_pass():
    reply = ("| 变量 | 系数 | 标准误 | p 值 | 95% CI |\n|---|---|---|---|---|\n"
             "| **educ** (内生变量) | **0.463** | 0.099 | < 0.001 | [0.269, 0.657] |\n"
             "| momeduc | 0.074 | 0.089 | 0.404 | [-0.100, 0.247] |")

    assert not check(reply, _given())


def test_a_calculated_value_in_a_term_row_passes():
    calc = {"role": "tool", "name": "calculate", "content": json.dumps(
        {"ok": True, "output": {"results": [{"expression": "0.463 - 0.074", "value": 0.389, "operands": ["0.463", "0.074"]}]}})}
    reply = "| 项 | 差值 |\n|---|---|\n| educ | 0.389 |"

    assert not check(reply, _given(calc))
    forged = dict(calc, content=calc["content"].replace("0.389", "0.404"))
    assert check(reply.replace("0.389", "0.404"), _given(forged))


def test_rows_naming_no_or_several_terms_are_left_to_the_general_check():
    reply = "| 指标 | 值 |\n|---|---|\n| R² | 0.515 |\n| educ 与 momeduc 之比 | 0.16 |"

    assert not any(":" in finding.text for finding in check(reply, _given()))


def test_one_term_row_uses_one_named_statistic_per_column_and_one_fit():
    other = {"role": "tool", "name": "inspect_project_model_coefficients", "content": json.dumps({"ok": True,
             "output": {"coefficients": [{"term": "educ", "estimate": 0.812, "std_error": 0.123, "p_value": 0.252}]}})}
    headings = "| term | Estimate | Std. Error | p-value |\n|---|---|---|---|\n"
    assert not check(headings + "| educ | 0.463 | 0.099 | 0.000003 |", _given(other))
    assert not check(headings + "| educ | 0.812 | 0.123 | 0.252 |", _given(other))
    assert check(headings + "| educ | 0.812 | 0.123 | 0.812 |", _given(other))
    assert check(headings + "| educ | 0.463 | 0.123 | 0.252 |", _given(other))
    assert check(headings + "| educ | 0.099 | 0.463 | 0.000003 |", _given())
    assert check(headings + "| educ | 0.463 | 0.099 | 0.463 |", _given())


def _beside_the_selected_model(*coefficients):
    context = {"node_summary": {"metrics": {"coefficients": [
        {"display_name": name, "variable": name, "estimate": estimate, "std_error": error, "p_value": p}
        for name, estimate, error, p in coefficients]}}}
    return [{"role": "system", "name": "workbench_context",
             "content": "Workbench read-only context. Do not invent facts or execute actions.\n" + json.dumps(context)}, *_given()]


def test_a_new_fit_may_be_compared_with_the_selected_model():
    """Live acceptance C2 on a19c0f77d (2026-12-26): the selected model's own coefficients, given to the model with the
    question, were flagged as matching no result once the new fit had reported the same terms."""
    messages = _beside_the_selected_model(("educ", 0.1075, 0.0141, 0.032), ("exper", 0.0416, 0.0132, 0.0017))
    reply = ("| 变量 | 原系数 | 原 p 值 | 新系数 |\n|---|---|---|---|\n| educ | 0.108 | 0.032 | 0.463 |\n")

    assert not check(reply, messages)
    assert {item.text for item in check(reply.replace("0.108", "0.118"), messages)} == {"0.118"}
    assert "educ: 0.042" in {item.text for item in check(reply.replace("0.108", "0.042"), messages)}


def test_the_selected_model_alone_adds_no_row_to_check():
    messages = _beside_the_selected_model(("exper", 0.0416, 0.0132, 0.0017))
    assert not any(item.text.startswith("exper:") for item in check("| 变量 | 值 |\n|---|---|\n| exper | 0.463 |", messages))
