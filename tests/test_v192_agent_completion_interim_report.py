"""A delivered interim report and the scientific completion decision have separate evidence."""
from workbench.agent.completion import partial_notice
from workbench.agent.completion_saved_report import published_report


def test_partial_report_opens_only_on_the_checked_reply_and_keeps_scientific_gaps():
    ref = {"run_id": "run", "artifact_id": "html", "sha256": "a" * 64}
    missing = ["did:model:did", "did:diagnostics:computed_and_model_bound", "report:registered_nonempty"]
    check = {"scope": "analysis", "status": "partial", "missing": missing, "analysis_request_sha256": ["b"*64],
             "interim_report": {"report": ref, "source_steps": 2, "question_sha256": "b"*64}}
    payload = {"role": "assistant", "stop_reason": "stop", "analysis_completion": {"status": "partial"},
               "completion_check": check}
    reader = partial_notice(check, "en")
    assert "interim report" in reader and "DID" in reader and "diagnostic" in reader
    assert "Fit the primary model" not in reader and "report with verified result sources is missing" not in reader
    assert check["missing"] == missing and published_report(payload) == ref
    assert published_report({**payload, "review_pending": True}) is None
    assert published_report({**payload, "analysis_completion": {"status": "out_of_scope"}}) is None
