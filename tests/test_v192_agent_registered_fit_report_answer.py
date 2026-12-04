"""A registered report owns its reader summary only for the question that produced it."""
from workbench.agent.completion import enforce_request_scope
from workbench.agent.requested_fit_outputs import render_fit_report
from workbench.canonical import sha256_canonical


def test_reader_uses_all_fitted_terms_and_registered_probability_display():
    ref = {"run_id": "fit", "artifact_id": "model"}
    model = {"y_column": "net_income", "x_columns": ["years", "exposure"], "nobs": 80,
             "coefficients": {"years": {"estimate": 0.2, "ci_lower": 0.1, "ci_upper": 0.3},
                              "exposure": {"estimate": 0.4, "ci_lower": 0.22, "ci_upper": 0.58}},
             "inference_config": {"confidence_level": 0.95}}
    identity = ("fit", "model")
    projection = {"fits": [(ref, model, {})], "intervals": {identity},
                  "diagnostics": {identity: {"breusch_pagan": {"lm": 41.0, "p_value": 1e-9}}}}
    for language in ("en", "zh"):
        answer = render_fit_report(projection, language)
        assert "years = 0.2" in answer and "exposure = 0.4" in answer
        assert "95% CI [0.22, 0.58]" in answer and "p < 0.001" in answer and "p = 0" not in answer
        assert "20%" not in answer and "40%" not in answer


def test_comparison_answer_and_link_cannot_be_republished_for_a_different_request():
    question = "Estimate the coefficient and write the report."
    check = {"scope": "question", "status": "requirements_met", "missing": [],
             "fit_report_request_sha256": sha256_canonical(question),
             "approved_result_answer": "The registered estimate is 0.2.", "saved_question_report": {"report": {}}}
    for same in (question, "Continue.", "继续"):
        assert enforce_request_scope(check, same).get("approved_result_answer")
    other = enforce_request_scope(check, "Only change the graph title.")
    assert "approved_result_answer" not in other and "saved_question_report" not in other
