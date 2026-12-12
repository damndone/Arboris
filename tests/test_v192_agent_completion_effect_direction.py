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


def test_sign_follows_the_permitted_public_artifact_after_journal_projection(tmp_path):
    from workbench.agent.context import ContextBuilder
    from workbench.agent.operation_outcome import outcome_text
    from workbench.agent.prefetch_design import correction_evidence
    from workbench.agent.session import JsonlSessionRepository
    from workbench.egress import EgressPolicy, save_policy
    from workbench.llm.config import LLMConfig

    repo = JsonlSessionRepository(tmp_path / "workbench")
    repo.create_session("s", chain_id="c", role="chain")
    question, internal = _messages(0.02476)
    receipt = json.loads(internal["content"])
    product, = receipt["outputs"]["post_estimation_results"]
    ref = {"operation_record_id": "rec", "artifact_id": "effect", "artifact_type": "post_estimation"}
    artifact = {"artifact_id": "effect", "artifact_type": "post_estimation", "evidence_ref": ref,
                "result": product["result"]}
    step = {"step_id": "change", "operation_id": product["operation_id"], "status": "completed",
            "read_with": {"operation_record_id": "rec"}, "artifacts": [artifact]}
    facts = {"operation_record_id": "rec", "status": "completed", "results": [step]}
    repo.append("s", "message", question)
    repo.append("s", "custom_message", {"message_type": "operation_result", "operation_result": receipt,
                                         "content": internal["content"]})
    repo.append("s", "custom_message", {"message_type": "agent_operation_result", "metadata": facts,
                "name": "workbench_operation_result", "content": outcome_text(facts)})
    messages = ContextBuilder(repo).build("s").messages
    config = LLMConfig("https://model.invalid/v1", "offline", "mock", provider_id="reader")
    visible = correction_evidence(messages, project=tmp_path, config=config, can_read=True)
    assert json.dumps(visible).count("0.02476") == 1
    wrong = "续约概率下降 2.48 个百分点。"
    assert check(wrong, visible), "Check the signed change on the confirmed result, not only on the local journal"
    assert not check("续约概率提高 2.48 个百分点。", visible)
    assert not check(wrong, visible + [question])
    assert not check(wrong, [{**question, "content": messages[-1]["content"]}])
    output = {"operation": {"record_id": "rec", "status": "completed"}, "executed": True, "results": [step]}
    tool = {"role": "tool", "name": "run_operation", "content": json.dumps({"ok": True, "output": output})}
    assert check(wrong, [question, tool]) and check(wrong, visible + [tool])
    artifact["evidence_ref"] = {**ref, "operation_record_id": "another"}
    assert not check(wrong, [question, {**tool, "content": json.dumps({"ok": True, "output": output})}])
    artifact["evidence_ref"] = ref
    step["artifacts"].append({**artifact, "artifact_id": "other", "evidence_ref": {**ref, "artifact_id": "other"}})
    assert not check(wrong, [question, {**tool, "content": json.dumps({"ok": True, "output": output})}])
    save_policy(tmp_path, EgressPolicy(providers={"reader": frozenset({"workbench_state"})}))
    assert "0.02476" not in str(correction_evidence(messages, project=tmp_path, config=config, can_read=True))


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
