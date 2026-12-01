import json

from workbench.agent.numeric_grounding import check


def _messages(estimate):
    result = {"operation": "discrete_change", "scale": "response_probability",
              "outcome_event_label": "renewal", "outcome": "续约", "estimate": estimate, "std_error": 0.012}
    product = {"operation_id": "postestimation.discrete_change", "artifact_type": "post_estimation",
               "artifact_id": "effect", "run_id": "fitted", "result": result}
    receipt = {"status": "completed", "outputs": {"post_estimation_results": [product]}}
    return [{"role": "user", "content": "Estimate the change."},
            {"role": "system", "name": "workbench", "content": json.dumps(receipt)}]


def test_direction_applies_to_the_named_probability_effect_at_its_written_precision():
    messages = _messages(-0.02476)
    assert not check("平均预测续约概率下降 2.48 个百分点，标准误为 1.2 个百分点。", messages)
    assert not check("The probability of renewal decreased by 2.48 percentage points.", messages)
    assert check("Renewal probability increased by 2.48 percentage points.", messages)
    positive = _messages(0.02476)
    finding, = check("平均预测续约概率下降 2.48 个百分点。", positive)
    assert finding.closest == ("+2.48 pp",)
    assert check("续约概率下降了约 2.48 个百分点。", positive)
    assert check("The probability of renewal decreased by approximately 2.48 percentage points.", positive)
    assert not check("续约概率下降了约 2.48 个百分点。", messages)
    assert not check("续约概率提高 2.48 个百分点，标准误 1.2。", positive)
    assert check("续约概率提高 1.2 个百分点。", positive)
    assert not check("未续约概率下降 2.48 个百分点。", positive)
    assert not check("Renewal probability increased by 2.48 percentage points (SE 1.2).", positive)
    assert not check("Renewal probability increased by 2.48 percentage points (SE 1.2).", messages + [
        {"role": "user", "content": "An unrelated question about 2.48 and 1.2."}])


def test_exhausted_numeric_repair_marks_the_final_question_partial():
    from workbench.agent.completion_status import decide

    payload = {"content": "See the unverified numbers.", "stop_reason": "stop",
               "completion_check": {"scope": "question", "status": "requirements_met", "missing": [],
                                    "playbook_status": "requirements_met"},
               "numeric_check": {"unverified": [{"text": "decreased by 2.48"}]}}
    decide(payload, "en")
    assert payload["analysis_completion"]["status"] == "partial"
    assert payload["completion_check"]["missing"] == ["question:answer_numbers_unverified"]
    assert payload["completion_check"]["status"] == "partial"
    assert payload["completion_check"]["playbook_status"] == "requirements_met"
