from pathlib import Path
from types import SimpleNamespace

import pytest

from workbench.canonical import sha256_canonical
from workbench.agent import request_fit_report


@pytest.mark.parametrize("change", ["none", "same_words_new_entry", "rebound_same_words", "different_question", "pending_step",
                                    "partial_receipt", "wrong_question_receipt", "wrong_report_request"])
def test_continue_requires_the_current_completed_plan_and_its_verified_report(monkeypatch, change):
    question = "Estimate the training effect."
    digest = sha256_canonical(question)
    request = {"entry_id": "original", "session_id": "current", "kind": "user_message", "sha256": digest}
    chain = sha256_canonical([None, request])
    if change == "rebound_same_words":
        chain = sha256_canonical([chain, request])
    plan = SimpleNamespace(status="approved" if change == "pending_step" else "completed",
                           plan_id="plan", version=3, delivery_request_sha256=digest,
                           task_requirements={"latest_request": request, "fit_outputs": ["report"], "request_chain_sha256": chain})
    monkeypatch.setattr(request_fit_report.PlanStore, "current", lambda store, session: plan)
    context = SimpleNamespace(messages=[{"role": "user", "content": question},
                                        {"role": "user", "name": "workbench_continuation"}],
                              source_entry_ids=["later" if change == "same_words_new_entry" else "original", "note"])
    check = {"status": "requirements_met", "scope": "question", "missing": [],
             "fit_report_request_sha256": digest, "approved_result_answer": "Verified result.",
             "criteria_verification": {"plan_id": "plan", "plan_version": 3, "status": "requirements_met"},
             "saved_question_report": {"question_sha256": digest, "report": {"artifact_id": "report",
                                       "run_id": "run", "sha256": "a" * 64}}}
    if change == "partial_receipt":
        check.update(status="partial", missing=["report"])
    if change == "wrong_question_receipt":
        check["fit_report_request_sha256"] = "e" * 64
    if change == "wrong_report_request":
        check["saved_question_report"]["question_sha256"] = "c" * 64
    calls = []
    core = SimpleNamespace(session_id="current", repository=SimpleNamespace(root=Path(".")),
                           _user_text="A new question" if change == "different_question" else question,
                           completion_check=lambda: calls.append(1) or check)
    assert request_fit_report.checked_report(core, context) == (check if change == "none" else None)
    assert len(calls) == int(change not in {"same_words_new_entry", "rebound_same_words", "different_question", "pending_step"})


@pytest.mark.parametrize("interruption", ["after_journal", "abort", "timeout"])
def test_verified_local_publication_obeys_command_state(tmp_path, monkeypatch, interruption):
    import asyncio

    from tests.test_agent_core_restart import Adapter, ProcessLost, setup

    question = "Estimate the training effect."
    answer = "Verified estimate and report."
    check = {"scope": "question", "status": "requirements_met", "missing": [], "bound_by_workbench": True,
             "approved_result_answer": answer,
             "saved_question_report": {"question_sha256": sha256_canonical(question),
                                       "report": {"run_id": "run", "artifact_id": "report", "sha256": "a" * 64}}}
    adapter = Adapter()
    core, store, repository = setup(tmp_path, adapter)
    core.tools = [{"tool_id": "inspect_operation_artifact"}]
    core.completion_check = lambda: check
    repository.append("session-a", "message", {"role": "user", "content": question, "command_id": "source"})
    repository.append("session-a", "custom_message", {"model_role": "user", "name": "workbench_continuation",
                                                      "content": "Continue."})

    def verified(agent, context):
        if interruption == "abort":
            agent._abort_requested = True
        if interruption == "timeout":
            monkeypatch.setattr(agent, "_turn_budget_elapsed", lambda: 45.)
        return check

    async def lose_process(*args, **kwargs):
        raise ProcessLost()

    monkeypatch.setattr(request_fit_report, "checked_report", verified)
    if interruption == "after_journal":
        monkeypatch.setattr(core, "_finish_assistant", lose_process)
        with pytest.raises(ProcessLost):
            asyncio.run(core.continue_(budget={"timeout_s": 30, "max_steps": 1}))
        [record] = store.list_active()
        resumed, _, _ = setup(tmp_path, adapter, create=False)
        resumed.tools = core.tools
        resumed.completion_check = lambda: check
        assert asyncio.run(resumed.resume(record.turn_id)) == answer
        assert store.get(record.turn_id).status == "completed"
        assert store.get(record.turn_id).steps_used == 0
    else:
        asyncio.run(core.continue_(budget={"timeout_s": 30, "max_steps": 1}))
    messages = [e.payload for e in repository.get_branch("session-a")
                if e.entry_type == "message" and e.payload.get("role") == "assistant"]
    assert len(messages) == 1
    if interruption == "after_journal":
        assert messages[0]["content"] == answer
        assert "model_response_sha256" not in messages[0]["analysis_completion"]
    else:
        assert messages[0].get("error") == ("agent_aborted" if interruption == "abort" else "agent_timeout")
        assert messages[0]["content"] != answer
    assert not adapter.requests
