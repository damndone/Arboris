"""A missing focused proof resumes the evidence work in the originating command."""
from tests.test_agent_completion_recovery_wording import _core
from workbench.agent.recovery import prepare_completion_recovery


def test_missing_focused_evidence_requests_only_the_missing_field(tmp_path):
    question = "What type is the site column?"
    core, payload, entry = _core(tmp_path, question)
    from workbench.canonical import sha256_canonical
    payload["completion_check"] = {
        "status": "partial", "scope": "question", "missing": ["question:field_evidence"],
        "recovery_action": "inspect_and_repair", "recovery_scope": "focused_evidence",
        "recovery_question_sha256": sha256_canonical(question),
        "next_step": "Inspect the registered site field using inspect_data_schema.",
    }

    assert prepare_completion_recovery(core, payload, entry)
    assert prepare_completion_recovery(core, payload, entry)
    repairs = [e.payload for e in core.repository.get_branch(core.session_id)
               if e.payload.get("message_type") == "completion_recovery"]
    assert len(repairs) == 1
    text = repairs[0]["content"]
    assert payload["completion_check"]["next_step"] in text
    assert "primary model" not in text and "update_plan" not in text


def test_unproved_final_answer_keeps_its_words_and_is_marked_unverified_beside_them():
    from workbench.agent.completion import qualify_protocol_markers, verification_view
    from workbench.agent.completion_status import decide
    check = {"scope": "question", "status": "partial", "missing": ["question:fit_step_receipt"],
             "recovery_scope": "focused_evidence"}
    content = qualify_protocol_markers("FINAL ANSWER: 2.87", "delivery status unverified")
    payload = {"content": content, "stop_reason": "stop", "completion_check": check}
    decide(payload, "en")
    assert payload["content"].startswith("FINAL ANSWER: 2.87")
    assert payload["analysis_completion"]["status"] == "partial"
    view = verification_view(check)
    assert view["status"] == "unverified" and view["unverified"]
