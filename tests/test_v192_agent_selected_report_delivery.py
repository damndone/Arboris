"""An approved comparison can finish from its saved estimates without certifying a new fit."""
from types import SimpleNamespace

import pytest

from workbench.agent.completion import enforce_request_scope, publication
from workbench.agent.completion_report import _reason
from workbench.agent.completion_saved_report import covers_saved_comparison, published_report
from workbench.canonical import sha256_canonical


def test_report_ends_only_the_approved_comparison_of_the_declared_saved_target():
    target = {"estimand": "ATT", "outcome": "earnings", "treatment": "cohort"}
    refs = [{"run_id": "r", "artifact_id": "diag", "role": "diagnostic"}]
    contract = {"scope": "question", "playbooks": [], "target": target, "requirements": [
        {"operation": {"operation_id": "report.compose", "spec": {"result_refs": refs}}}]}
    report = {"estimates": [{"target": target}]}
    step = SimpleNamespace(status="done", operation_ids=("report.compose",))
    plan = SimpleNamespace(completion=contract, steps=[step], task_requirements={"follow_up_to": {"version": 1}})
    checked = {"status": "requirements_met"}
    assert covers_saved_comparison(plan, report, checked)
    for field, value in (("estimand", "ATC"), ("outcome", "hours"), ("treatment", "policy")):
        plan.completion = {**contract, "target": {**target, field: value}}
        assert not covers_saved_comparison(plan, report, checked)
    plan.completion = contract
    plan.steps.append(SimpleNamespace(status="pending", operation_ids=("model.genesis",)))
    assert not covers_saved_comparison(plan, report, checked)


@pytest.mark.parametrize("language", ["en", "zh"])
def test_report_link_and_estimate_belong_to_the_reviewed_request(language):
    question = "Compare the saved results." if language == "en" else "请比较已保存的结果。"
    ref = {"run_id": "r", "artifact_id": "html", "sha256": "c" * 64}
    check = {"scope": "question", "status": "requirements_met", "missing": [],
             "scientific_validity": "not_certified", "selected_question_report": {
                 "question_sha256": sha256_canonical(question), "report": ref, "covers_declared_targets": True,
                 "estimates": [{"method": "registered method", "estimand": "ATT", "estimate": 2.5}]}}
    payload = {"role": "assistant", "stop_reason": "stop", "analysis_completion": {"status": "question"},
               "completion_check": check}
    assert published_report(payload) == ref
    assert published_report({**payload, "review_pending": True}) is None
    assert published_report({**payload, "analysis_completion": {"status": "out_of_scope"}}) is None
    assert "ATT = 2.5" in publication("Calculate it again", check, language, request_text=question)
    unrelated = enforce_request_scope(check, "What is the new ATC?")
    assert unrelated["status"] == "partial" and "selected_question_report" not in unrelated


def test_success_guidance_is_private_and_a_failed_operation_explains_its_error():
    receipt = SimpleNamespace(ok=True, output={"executed": True, "guidance": "model instructions"},
                              error=None, error_details=[])
    assert _reason(receipt) == ""
    receipt.output = {"executed": False, "error": "source_changed", "guidance": "inspect the result"}
    assert _reason(receipt) == "source_changed"


def test_collection_with_another_diagnostic_cannot_deliver_the_approved_report():
    from workbench.agent.completion_saved_report import selected_report_output

    selected = {"run_id": "fit", "artifact_id": "diagnostic", "role": "diagnostic"}
    artifacts = {
        "html": SimpleNamespace(artifact_type="report", suffix=".html", inputs=("collection",)),
        "collection": SimpleNamespace(artifact_type="report_collection", payload={
            "workflow_id": "workflow", "workflow_plan_fingerprint": "original",
            "result_sources": [{**selected, "artifact_id": "another_diagnostic", "sha256": "saved"}]}),
        "diagnostic": SimpleNamespace(sha256="saved")}
    products = SimpleNamespace(load=lambda ref: artifacts[ref["artifact_id"]])
    record = SimpleNamespace(target={"run_id": "source"}, execution={
        "workflow_id": "workflow", "workflow_plan_fingerprint": "original"})
    with pytest.raises(ValueError, match="approved_report_selection_unverified"):
        selected_report_output(products, record, {"artifact_ids": ["collection", "html"]}, record.target, [selected])
