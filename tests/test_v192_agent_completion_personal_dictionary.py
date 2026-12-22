"""A person's dictionary reply is evidence for one already-verified contrast."""
import pytest

from tests.test_agent_plan_preflight import SESSION, _execute_tool, fixture
from tests.test_v192_agent_completion_discrete_change import test_manual_discrete_change_and_agent_completion as run_contrast

QUESTION = "收入每增加 1 万元，拥有住房的概率变化多少？"


@pytest.mark.parametrize("answer,status,missing", [
    ("x1 表示收入，以千元为单位；yb=1 表示拥有住房。", "requirements_met", []),
    ("数据字典：x1：收入（千元）；yb=1：拥有住房。", "requirements_met", []),
    ("x1 表示收入，以千元为单位。", "partial", ["outcome"]),
    ("x1 表示收入，以元为单位；yb=1 表示拥有住房。", "partial", []),
    ("x1 表示收入，以千元为单位；yb=1 表示拥有住房。现在分析另一个城市。", "partial", None),
    ("例如“x1 表示收入，以千元为单位；yb=1 表示拥有住房。”", "partial", None),
    ("x1 表示收入，以千元为单位；yb=0 表示拥有住房。", "partial", None),
])
def test_reply_binds_only_verified_source_and_result(fixture, answer, status, missing):
    run_contrast(fixture, QUESTION, {}, 10, False)
    pending = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    fixture.repository.append(SESSION, "message", {"role":"assistant", "content":"请确认数据定义。",
                              "completion_check":pending, "stop_reason":"stop"})
    person = fixture.repository.append(SESSION, "message", {"role":"user", "content":answer, "command_id":"definition"})
    checked = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert checked["status"] == status
    definition = checked.get("user_probability_definition")
    if missing is None:
        assert not definition
    else:
        assert definition["source"]["entry_id"] == person.entry_id
        assert definition["source"]["session_id"] == SESSION
        assert (checked.get("probability_change_clarification") or {}).get("fields", []) == missing
        assert definition["result_ref"]["artifact_id"] != definition["dataset_ref"]["artifact_id"]


def test_remaining_fields_can_be_confirmed_separately_and_are_not_project_metadata(fixture):
    run_contrast(fixture, QUESTION, {}, 10, False)
    check = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    for i, answer in enumerate(("x1 表示收入，以千元为单位。", "yb=1 表示拥有住房。")):
        fixture.repository.append(SESSION, "message", {"role":"assistant", "content":"请确认。",
                                  "completion_check":check, "stop_reason":"stop"})
        fixture.repository.append(SESSION, "message", {"role":"user", "content":answer, "command_id":f"reply-{i}"})
        check = _execute_tool(fixture, "inspect_analysis_completion", {}).output
        if i == 0:
            assert check["probability_change_clarification"]["fields"] == ["outcome"]
    assert check["status"] == "requirements_met"
    fields = check["user_probability_definition"]["fields"]
    assert fields["variable"]["source"] == fields["unit"]["source"] != fields["outcome"]["source"]
    fixture.repository.append(SESSION, "message", {"role":"user", "content":"换一个问题，比较两个地区。", "command_id":"other"})
    changed = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert not changed.get("user_probability_definition") and changed["status"] == "partial"


def test_mismatched_evidence_scope_cannot_adopt_a_dictionary(fixture):
    run_contrast(fixture, QUESTION, {}, 10, False)
    check = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    fixture.repository.append(SESSION, "message", {"role":"assistant", "content":"请确认。",
        "completion_check":{**check,"verified_manifest_sha256":"0"*64}, "stop_reason":"stop"})
    fixture.repository.append(SESSION, "message", {"role":"user", "content":"x1 表示收入，以千元为单位；yb=1 表示拥有住房。",
                              "command_id":"reply"})
    changed = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert not changed.get("user_probability_definition") and changed["status"] == "partial"


def test_agent_consumes_dictionary_without_an_adapter_step_or_new_operations(fixture, monkeypatch):
    import asyncio
    from workbench.agent.completion import partial_notice

    run_contrast(fixture, QUESTION, {}, 10, False)
    pending = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    fixture.repository.append(SESSION, "message", {"role":"assistant", "content":"请确认。",
                              "completion_check":pending, "stop_reason":"stop"})
    _, core = fixture.orchestrator._chain("chain-a")
    monkeypatch.setattr(core.adapter, "stream", lambda _: pytest.fail("dictionary reply must stay local"))
    records = fixture.orchestrator.operation_store.list_records()
    first = asyncio.run(core.prompt("x1 表示收入，以元为单位。"))
    assert "yb" in first and "一个原始单位表示多少元" not in first
    second = asyncio.run(core.prompt("yb=1 表示拥有住房。"))
    wrong = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert wrong["status"] == "partial" and "增量" in second
    assert "回复「继续」" not in partial_notice(wrong, "zh")
    answer = asyncio.run(core.prompt("x1 的单位是千元。"))
    checked = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert checked["status"] == "requirements_met" and "本会话" in answer and "百分点" in answer
    assert fixture.orchestrator.operation_store.list_records() == records


def test_conversation_cannot_override_registered_currency(fixture):
    run_contrast(fixture, QUESTION, {"x1": "收入（千元）"}, 10, False)
    pending = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert pending["probability_change_clarification"]["fields"] == ["outcome"]
    fixture.repository.append(SESSION, "message", {"role":"assistant", "content":"请确认。",
                              "completion_check":pending, "stop_reason":"stop"})
    fixture.repository.append(SESSION, "message", {"role":"user", "content":"x1 的单位是元；yb=1 表示拥有住房。",
                              "command_id":"currency"})
    check = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert check["status"] == "partial" and not check.get("user_probability_definition")
