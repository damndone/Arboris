"""Exercise the real Agent request, egress and dispatcher with a scripted HTTP transport."""

import asyncio
import json
from dataclasses import replace

from jsonschema import Draft202012Validator
import pytest

from tests.test_agent_core_restart import Adapter, ProcessLost, Runtime, setup as restart
from tests.test_research_intents import DID, data, design_fixture
from tests.test_research_preparation import CONTRACT, SCHEMA, STEPS, request, selected
from tests.test_v192_agent_request_projection import offered, setup
from tests.test_v192_agent_request_workflow_estimates import receipt, workflow_receipt
from workbench.agent.context import ContextBuilder
from workbench.agent.core_parts.finish import ANSWER_CHECKS
from workbench.agent.model import ModelRequest, ModelStreamEvent, provider_request_parts
from workbench.agent.operation_outcome import outcome_text
from workbench.agent.plans import Plan, PlanProposalRef, PlanStep, PlanStore
from workbench.agent.progressive import _batch_mode, _inspected_form, discovery_request, offered_call
from workbench.agent.protocol import CONTINUATION_NOTE, chain_agent_protocol, step_vocabulary_lines
from workbench.agent.operations import OperationRegistry
from workbench.agent.turn_journal import TurnRecoveryRequired
from workbench.agent.workflow_contracts import workflow_step_operations
from workbench.research_intents import agent_intent_schema


SWITCH = "WORKBENCH_AGENT_PROGRESSIVE"
DETAIL = "inspect_request_details"


def exchange(root, monkeypatch, *batches, initial=False):
    sent = []

    def respond(bodies):
        sent.append(bodies[-1])
        if len(sent) > len(batches):
            return {"content": "Checked."}, "stop"
        return {"tool_calls": [
            {"index": i, "id": f"read-{len(sent)}-{i}", "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}
            for i, (name, args) in enumerate(batches[len(sent)-1])
        ]}, "tool_calls"

    monkeypatch.setenv(SWITCH, "1")
    repo, registry, ask = setup(root, monkeypatch, respond=respond, first_plan=initial, max_steps=max(3, len(batches) + 1))
    ask("查看数据和方法限制。")
    return sent, registry, ask, repo


def replies(body):
    return [json.loads(m["content"]) for m in body["messages"] if m["role"] == "tool"]


@pytest.mark.parametrize("progressive", ["0", "1"])
def test_workflow_copy_contains_only_the_current_forms(tmp_path, monkeypatch, progressive):
    from workbench.agent import tools

    monkeypatch.setenv(SWITCH, progressive)
    _, registry, ask = setup(tmp_path, monkeypatch)
    copied = []
    clone = tools.deepcopy
    full = registry.catalog()["run_operation"]

    def observe(view):
        if isinstance(view, dict) and view.get("tool_id") == "run_operation":
            copied.append(view["input_schema"])
        return clone(view)

    monkeypatch.setattr(tools, "deepcopy", observe)
    sent = offered(ask("解释上一条结果。"))["run_operation"]["parameters"]
    assert len(copied) == 1
    assert copied[0]["properties"].keys() == sent["properties"].keys(), "Filter the live forms before copying"
    assert len(copied[0]["oneOf"]) == len(sent["oneOf"])
    assert registry.catalog()["run_operation"] == full


def test_progressive_turn_materializes_only_the_selected_descriptors(tmp_path, monkeypatch):
    from workbench.agent.tools import ToolDefinition

    monkeypatch.setenv(SWITCH, "1")
    observed = []
    describe = ToolDefinition.descriptor

    def publish(definition, *args):
        observed.append(definition.tool_id)
        return describe(definition, *args)

    monkeypatch.setattr(ToolDefinition, "descriptor", publish)
    repo, _, ask = setup(tmp_path, monkeypatch)
    for question in ("解释上一条结果。", "再换个单位。"):
        body = ask(question)
        assert len(observed) == len(set(observed)) == len(offered(body)) <= 12
        assert set(observed) == offered(body).keys()
        last = [e.payload for e in repo.get_branch("chain") if e.payload.get("role") == "assistant"][-1]
        assert last["declaration_reasons"] and "declaration_reasons" not in json.dumps(body)
        observed.clear()


@pytest.mark.parametrize("value", [["inspect_diagnostics"], "inspect_diagnostics", '["inspect_diagnostics"]'])
def test_details_follow_the_readers_validated_arguments(tmp_path, monkeypatch, value):
    (first, next_call), _, _, _ = exchange(tmp_path, monkeypatch, [(DETAIL, {"tools": value, "protocol": None})])
    assert replies(next_call)[-1]["ok"]
    assert set(offered(next_call)) - set(offered(first)) == {"inspect_diagnostics"}


def test_expansion_reasons_stay_local_and_only_activate_the_named_tools(tmp_path, monkeypatch):
    sent, _, _, repo = exchange(tmp_path, monkeypatch, [(DETAIL, {"tools": ["inspect_diagnostics"]})],
                                 [(DETAIL, {"protocol": True})])
    reasons = [entry.payload["declaration_reasons"] for entry in repo.get_branch("chain")
               if entry.payload.get("role") == "assistant"]
    assert reasons == [["starter"], ["starter", "requested_tools"], ["requested_protocol"]]
    assert set(offered(sent[1])) - set(offered(sent[0])) == {"inspect_diagnostics"}
    assert not any(key in json.dumps(sent) for key in ("declaration_reasons", "offered_tools", "plan_reference"))


def test_plan_forms_follow_prepared_steps_on_the_wire(tmp_path, monkeypatch):
    monkeypatch.setenv(SWITCH, "1")
    repo, registry, ask = setup(tmp_path, monkeypatch)
    store = PlanStore(repo.root)
    step = PlanStep("s", "Explore", ("statistical.explore",))
    plan = Plan("p", 1, "draft", "Explore", (), (step,), ("analyze",))

    def send(version, item):
        store.save("chain", replace(plan, version=version, steps=(item,)))
        body = ask("继续分析")
        tools = offered(body)
        if version == 2:
            assert {"inspect_operation_artifact", DETAIL} <= tools.keys() < {
                t["tool_id"] for t in registry.descriptors()}, "Keep readers and catalog access on an open plan"
            assert step_vocabulary_lines() not in body["messages"][0]["content"]
        return tools["run_operation"]["parameters"]

    first = send(1, step)
    assert set(first["properties"]) == {"source", "intent"}, "Show only usable intent fields before binding"
    bound = replace(step, proposal_ref=PlanProposalRef("a", 1, "f" * 64))
    assert Draft202012Validator(send(2, bound)).is_valid({"plan_step_id": "s"})
    request = ModelRequest(tools=registry.descriptors(), messages=[
        {"role": "system", "name": "workbench_agent_protocol", "content": chain_agent_protocol(OperationRegistry())},
        {"role": "user", "content": "Explore"}, {"role": "assistant", "content": "Pending"},
        {"role": "user", "content": CONTINUATION_NOTE}])
    scoped, mode = discovery_request(request, 0, plan=plan)
    assert mode == "expanded" and len(scoped.tools) < len(request.tools), "Retain the open plan on continuation"
    assert discovery_request(request, 1, plan=plan)[0].tools == scoped.tools, "Keep the same forms on a follow-up within a turn"
    assert not discovery_request(replace(request, full_workflow_protocol=True), 0, plan=plan)[1]
    done = send(3, replace(bound, status="done"))
    assert "plan_step_id" not in done["properties"] and "request_ref" in done["properties"]
    assert not Draft202012Validator(done).is_valid({"plan_step_id": "s"})
    for mode in ("workflow", "expanded", False):
        assert not offered_call({"tool_id": "run_operation", "arguments": {"plan_step_id": "s"}},
                                {"run_operation"}, discovery=mode, plan_reference=False)


def test_continuation_needs_a_local_successful_receipt_and_keeps_reader_contracts(tmp_path, monkeypatch):
    def resume(session, *, previous=None, inline=False, summary=False, **extra):
        repo, registry, _ = setup(tmp_path, monkeypatch, session=session)
        if previous:
            repo.append(session, "message", {"role": "assistant", "content": "", "tool_calls": [
                {"tool_id": "run_operation", "arguments": previous, "tool_call_id": "prepared"}]})
            repo.append(session, "message", {"role": "tool", "name": "run_operation",
                        "tool_call_id": "prepared", "content": '{"ok":true}'})
        metadata = {"status": "completed", "results": [{"status": "completed", "artifacts": ["table"]}], **extra}
        repo.append(session, "custom_message", {"message_type": "agent_operation_result",
                    "name": "workbench_operation_result", "content": outcome_text(metadata) if summary else "Receipt",
                    "metadata": metadata})
        repo.append(session, "custom_message", {"message_type": "agent_continuation", "model_role": "user",
                    "name": "workbench_continuation", "content": CONTINUATION_NOTE})
        state = ContextBuilder(repo).build(session, chronological_state=True)
        request = ModelRequest(messages=state.messages, tools=registry.descriptors())
        scoped, limited = discovery_request(request, 0, completed_result=state.continuing_completed_result,
                                            inline_results=state.inline_results)
        assert scoped.messages[1:] == request.messages[1:]
        if state.continuing_completed_result:
            names = {t["tool_id"] for t in scoped.tools}
            assert limited and names < {t["tool_id"] for t in request.tools} and "export_dataset" not in names
            if summary:
                assert {"inspect_operation_artifact", "inspect_completed_operations"} <= names
                assert len(names) <= 14 and "inspect_project_model_coefficients" not in names
                assert "egress_withheld" in str(scoped.tools), "Do not request a restricted result through another tool"
            elif inline:
                assert "inspect_request_details" in names and "inspect_operation_artifact" not in names
                assert len(names) <= 12, "Keep the starter when an addressable result is already attached"
            else:
                assert {"inspect_operation_artifact", "inspect_completed_operations"} <= names
                assert "Notebook" in str(scoped.tools)
            assert (limited == "workflow") == bool(previous and previous.get("operation_id")), (
                "Preserve the previous workflow form alongside readers after a confirmed result")
        else:
            assert not limited and scoped.tools == request.tools
        return scoped.messages[0]["content"]

    full = chain_agent_protocol(OperationRegistry())
    assert step_vocabulary_lines() not in resume("ready")
    assert step_vocabulary_lines() not in resume("continuing", previous={"operation_id": "operation.multi_step"})
    assert step_vocabulary_lines() not in resume("intent", previous={"source": {}, "intent": {}})
    table = {"status": "completed", "operation_id": "data.subset", "artifacts": [],
             "artifacts_without_result_view": ["derived"]}
    visible = {"status": "completed", "artifacts": ["summary"]}
    assert step_vocabulary_lines() not in resume("mixed", results=[table, visible])
    assert resume("only-table", results=[table]) == full
    handoff = dict(table, step_id="sample", input_for_next_step={
        "spec.source": {"from_step": "sample", "output": "produced_dataset"}})
    assert step_vocabulary_lines() not in resume("verified-source", results=[handoff], inline=True)
    repo, _, _ = setup(tmp_path, monkeypatch)
    prepared = workflow_receipt(repo).payload["metadata"]["results"][0]
    fitted = dict(prepared, artifacts=[])
    assert step_vocabulary_lines() not in resume("fitted", results=[handoff, fitted], inline=True)
    assert resume("wrong-fit", results=[handoff, dict(fitted, model_branches=[])]) == full
    assert resume("partial-model", results=[handoff, fitted], delivery={"status": "partial", "missing": ["report"]}) == full
    assert step_vocabulary_lines() not in resume("intermediate", results=[handoff], inline=True,
                                                delivery={"status": "partial", "missing": ["fit"]})
    artifact = {"artifact_id": "summary", "result": {"count": 77}, "evidence_ref": {"artifact_id": "summary"}}
    assert step_vocabulary_lines() not in resume("attached", results=[dict(visible, artifacts=[artifact])], inline=True)
    research = dict(visible, artifacts=[artifact], research={"results": [{"value": 77}]})
    assert step_vocabulary_lines() not in resume("summary", results=[research], summary=True)
    assert step_vocabulary_lines() not in resume("missing-view", results=[
        dict(visible, artifacts=[dict(artifact, available=False)])])
    assert resume("partial-fit", results=[dict(visible, artifacts=[artifact])],
                  delivery={"status": "partial", "missing": ["fit"]}) == full
    assert resume("wrong-source", results=[dict(handoff, step_id="other")]) == full
    assert resume("no-view", results=[dict(table, operation_id="statistical.explore"), visible]) == full
    assert resume("partial", delivery={"status": "partial", "missing": ["report"]}) == full
    assert resume("error", status="failed") == full
    assert resume("unfinished", results=[{"status": "running"}]) == full


def test_refused_design_offers_a_workflow_for_revision_only_after_a_matched_result():
    previous = {"role": "assistant", "discovery": True, "tool_calls": [
        {"tool_id": "run_operation", "tool_call_id": "bind", "arguments": {"source": {}, "intent": {}}}]}
    receipt = {"role": "tool", "name": "run_operation", "tool_call_id": "bind",
               "content": '{"ok":false,"error":"OperationValidationError"}'}
    assert _batch_mode([previous, receipt]) == "workflow", "Offer a typed correction after a design fails validation"
    assert _batch_mode([previous, dict(receipt, tool_call_id="other")]) is False
    assert _batch_mode([previous, dict(receipt, content='{"ok":false,"error":"permission_denied"}')]) is True


def test_only_unique_matching_details_activate_current_tools_and_protocol():
    from workbench.agent.request_details import requested_details

    selected = {"tools": ["inspect_diagnostics"], "references": ["earlier"], "protocol": True}
    call = {"tool_id": DETAIL, "tool_call_id": "chosen", "arguments": selected}
    assistant = {"role": "assistant", "tool_calls": [call]}
    receipt = {"role": "tool", "name": DETAIL, "tool_call_id": "chosen",
               "content": json.dumps({"ok": True, "output": selected})}
    assert requested_details([assistant, receipt]) == ({"inspect_diagnostics"}, {"earlier"}, True)
    assert requested_details([assistant, receipt, {"role": "user"}]) == (set(), {"earlier"}, False)
    for failure in ({"status": "partial"}, {"error": "failure"}, {"recovery": {"retry": True}}):
        reply = dict(receipt, content=json.dumps({"ok": True, "output": {**selected, **failure}}))
        assert requested_details([assistant, reply]) == (set(), set(), False), "Expand only from complete receipts"
    for batch in ([assistant, receipt, receipt], [dict(assistant, tool_calls=[call, call]), receipt],
                  [dict(assistant, tool_calls=[dict(call, arguments={})]), receipt],
                  [assistant, {"role": "user"}, receipt], [assistant, dict(receipt, tool_call_id="other")]):
        assert requested_details(batch) == (set(), set(), False), "Match a single result to its actual request"


def test_completion_opens_only_a_server_recommendation_from_this_batch():
    name = "inspect_analysis_completion"
    call = {"tool_id": name, "tool_call_id": "delivery", "arguments": {}}
    previous = {"role": "assistant", "discovery": True, "tool_calls": [call]}
    def receipt(ref):
        offer = {"kind": "report", "request_ref": ref}
        return {"role": "tool", "name": name, "tool_call_id": "delivery",
                "content": json.dumps({"ok": True, "output": {"operation_requests": [offer]}})}
    valid = receipt("opreq:" + "b" * 32 + ":0")
    assert _batch_mode([previous, valid]) == "reference"
    assert _batch_mode([previous, receipt("stale")]) is True
    assert not _batch_mode([dict(previous, tool_calls=[call, call]), valid, valid])
    assert not _batch_mode([previous, dict(valid, tool_call_id="other")])


def test_answer_correction_keeps_the_preceding_profile_only_for_a_paired_check():
    check = ANSWER_CHECKS[0]
    messages = [{"role": "assistant", "discovery": "workflow",
                 "tool_calls": [{"tool_id": "calculate", "tool_call_id": "number"}]},
                {"role": "tool", "name": "calculate", "tool_call_id": "number"},
                {"role": "assistant", check: {"finding": {}}}]
    assert _batch_mode([*messages, {"role": "user", "name": check}]) == "workflow"
    assert _batch_mode([*messages, {"role": "user"}]) is False
    assert _batch_mode([*messages, {"role": "user", "name": ANSWER_CHECKS[1]}]) is False


def test_tool_after_a_correction_keeps_the_workflow_prefix_but_respects_new_requests():
    forms = [{"tool_id": DETAIL}, {"tool_id": "run_operation", "input_schema": {},
                                   "workflow_context": "Check the source."}]

    def wire(history):
        return provider_request_parts(ModelRequest(messages=history, tools=forms), reasoning_source=None)

    def batch(ref):
        return [{"role": "assistant", "discovery": "workflow", "tool_calls": [
                    {"tool_id": "calculate", "tool_call_id": ref}]},
                {"role": "tool", "name": "calculate", "tool_call_id": ref, "content": "{}"}]

    history = [{"role": "user", "content": "Compare both periods."}, *batch("initial")]
    first, tools = wire(history)
    assert first[0]["name"] == "workbench_workflow_forms"
    for check in ANSWER_CHECKS[:2]:
        history.extend([{"role": "assistant", "content": "Draft", check: {"finding": {}}},
                        {"role": "user", "name": check, "content": "Verify."}])
        before, _ = wire(history)
        history.extend(batch(check))
        after, offered_tools = wire(history)
        assert after[:-2] == before and after[:len(first)] == first, "Anchor the instruction before the paired draft"
        assert offered_tools == tools
    for followup in ({"role": "user", "content": "New sample."},
                     {"role": "user", "name": ANSWER_CHECKS[0], "content": "Unpaired."}):
        later, _ = wire([*history, followup, *batch("later")])
        assert later[-4]["name"] == "workbench_workflow_forms" and later[-3] == followup


def test_review_of_a_local_result_reuses_the_scoped_request_and_rechecks_permissions(tmp_path, monkeypatch):
    from workbench.agent.request_details import request_messages
    from workbench.agent.session import EntryRef
    from workbench.egress import EgressPolicy, REQUEST_RESULT_REF, egress_project, guard_outgoing_messages, save_policy

    repo, registry, _ = setup(tmp_path, monkeypatch)
    tools = registry.descriptors()
    builder = ContextBuilder(repo)

    def project(step, command=None):
        options = {"review_command_id": command} if command else {}
        snapshot = builder.build("chain", chronological_state=True, **options)
        messages = request_messages(snapshot, repo, "chain", {t["tool_id"] for t in tools}, set())
        request = ModelRequest(messages=messages, tools=tools)
        return discovery_request(request, step, completed_result=snapshot.continuing_completed_result,
                                 inline_results=snapshot.inline_results)

    repo.append("chain", "message", {"role": "user", "content": "Explain the confirmed table."})
    repo.append("chain", "message", {"role": "assistant", "content": "", "tool_calls": [
        {"tool_id": "run_operation", "arguments": {"operation_id": "operation.multi_step"}, "tool_call_id": "job"}]})
    repo.append("chain", "message", {"role": "tool", "name": "run_operation",
                                     "tool_call_id": "job", "content": '{"ok":true}'})
    receipt(repo)
    repo.append("chain", "custom_message", {"name": "workbench_continuation", "message_type": "agent_continuation",
                "model_role": "user", "content": CONTINUATION_NOTE})
    initial, mode = project(0)
    assert mode == "workflow" and len(initial.tools) <= 12
    check = ANSWER_CHECKS[-1]
    record = {"finding": {"reason": "unsupported interpretation"}}
    draft = repo.append("chain", "message", {"role": "assistant", "content": "Draft", "stop_reason": "revised",
                        "command_id": "review", check: record})
    feedback = {"name": check, "message_type": check, "model_role": "user", "content": "Verify the evidence.",
                "metadata": {**record, "command_id": "review"}}
    repo.append("chain", "custom_message", feedback)
    ordinary, fallback = project(1)
    assert not fallback and ordinary.messages[-4][REQUEST_RESULT_REF]
    reviewed, scope = project(1, "review")
    assert scope == mode, "Keep the confirmed workflow form when a paired server check requests a correction"
    before, definitions = provider_request_parts(initial, reasoning_source=None)
    after, current = provider_request_parts(reviewed, reasoning_source=None)
    assert definitions == current
    assert not discovery_request(replace(reviewed, full_workflow_protocol=True), 1, completed_result=True)[1]
    assert not discovery_request(ordinary, 1, completed_result=True)[1], "Never resume from a shortened receipt"
    with egress_project(tmp_path):
        original = guard_outgoing_messages(before, base_url="https://example.invalid")
        shared = guard_outgoing_messages(after, base_url="https://example.invalid")
        assert original == shared[:-2], "Append the review only after rechecking and preserving the earlier evidence"
        save_policy(tmp_path, EgressPolicy(providers={"remote": frozenset({"workbench_state"})}))
        guarded = guard_outgoing_messages(after, base_url="https://example.invalid")
        assert "1234.56789" in shared[-4]["content"] and "1234.56789" not in guarded[-4]["content"]
    assert not project(1, "new-command")[1]
    repo.rewind("chain", EntryRef("chain", draft.entry_id))
    repo.append("chain", "custom_message", dict(feedback, metadata={"command_id": "review", "finding": {}}))
    assert not project(1, "review")[1], "Corrections must match the finding attached to the withdrawn turn"
    repo.rewind("chain", EntryRef("chain", draft.entry_id))
    repo.append("chain", "message", {"role": "user", "name": check, "content": feedback["content"]})
    assert not project(1, "review")[1], "An ordinary user message cannot serve as a server review"


def test_progressive_start_keeps_all_designs_and_a_stable_prefix_then_restores_exact_contracts(tmp_path, monkeypatch):
    from workbench.agent.analysis_integrity import ANALYSIS_INTEGRITY_RULES
    root, args, _ = selected(tmp_path)
    sent, registry, ask, _ = exchange(root, monkeypatch, [(SCHEMA, args)], [(CONTRACT, request(args))])
    first, second, expanded = sent
    assert first["tools"] == second["tools"] and first["messages"][0] == second["messages"][0]
    complete = chain_agent_protocol(OperationRegistry())
    assert step_vocabulary_lines() not in first["messages"][0]["content"]
    assert first["tools"][:-1] == expanded["tools"][:-1], "Keep every starter definition stable when activating a workflow"
    intro = first["messages"][0]["content"]
    assert ANALYSIS_INTEGRITY_RULES in intro and "requires_confirmation: true" in intro
    assert "Never infer treatment or timing" in intro and "prohibited_claims" in intro
    assert "graph.fork creates" not in intro and "graph.fork creates" in complete
    assert len(json.dumps(first, ensure_ascii=False, separators=(",", ":")).encode()) <= 46050, (
        "Defer workflow details through inspect_request_details and keep the research discovery request bounded")
    tools = offered(first)
    assert len(tools) <= 12, "Defer extra tool declarations through inspect_request_details"
    assert {SCHEMA, CONTRACT, DETAIL, "run_operation"} <= set(tools) == set(offered(expanded))
    narrow = tools["run_operation"]["parameters"]
    assert {"source", "intent"} == narrow["properties"].keys(), "Advertise only the forms dispatch can accept"
    for args in ({"operation_id": "operation.multi_step"}, {"request_ref": "opreq:" + "a"*32 + ":0"},
                 {"plan_step_id": "unprepared"}):
        assert not offered_call({"tool_id": "run_operation", "arguments": args}, tools, discovery=True)
    assert "Only source" in tools["run_operation"]["description"]
    assert not any(m.get("name") == "workbench_workflow_forms" for m in second["messages"])
    pinned = {"operation_id": "operation.multi_step", "proposal_ref": {"proposal_id": "hidden"}}
    assert not offered_call({"tool_id": "run_operation", "arguments": pinned}, tools, discovery="workflow")
    assert narrow["properties"]["intent"] == agent_intent_schema()
    assert not Draft202012Validator(narrow).is_valid({"request_ref": "f"*64})
    assert {"run_operation", CONTRACT, DETAIL} <= set(replies(second)[0]["output"]["next_actions"])
    assert set(offered(expanded)) < {t["tool_id"] for t in registry.descriptors()}
    assert first["messages"][0] == expanded["messages"][0]
    focused = expanded["messages"][0]["content"]
    assert step_vocabulary_lines() not in focused
    workflow, = [branch["properties"]["changes"] for branch in offered(expanded)["run_operation"]["parameters"]["oneOf"]
                 if "changes" in branch["properties"]]
    ids = workflow["properties"]["steps"]["items"]["properties"]["operation_id"]["enum"]
    assert set(ids) == set(workflow_step_operations())
    note, = [m for m in expanded["messages"] if m.get("name") == "workbench_workflow_forms"]
    assert note["role"] == "system" and "model_options by family: " in note["content"]
    output = replies(expanded)[-1]["output"]
    assert set(output["contract"]["step_vocabulary"]["step_operations"]) == set(STEPS)
    assert output["inspected_address"] == replies(second)[0]["output"]["inspected_address"]
    followup = ask("继续查看结果。")
    assert set(offered(followup)) == set(tools), "Start ordinary follow-ups from the current scope"
    assert followup["messages"][0] == first["messages"][0]


def test_capability_in_step_lookup_stays_narrow_until_real_step_contracts_are_available(tmp_path, monkeypatch):
    root, args, _ = selected(tmp_path)
    mixed = dict(request(args), step_operation_ids=["data.aggregate", "model.logit"])
    exact = dict(mixed, step_operation_ids=["data.aggregate", "model.genesis"])
    first, corrected, enabled = exchange(root, monkeypatch, [(CONTRACT, mixed)], [(CONTRACT, exact)])[0]
    assert first["tools"] == corrected["tools"] and corrected["tools"][:-1] == enabled["tools"][:-1], (
        "Recover a recognized capability in the compose form without republishing every tool")
    assert first["messages"][0] == corrected["messages"][0] == enabled["messages"][0]
    assert "proposal_fields" not in replies(corrected)[-1]["output"]
    assert not any(m.get("name") == "workbench_workflow_forms" for m in corrected["messages"])
    shape = offered(enabled)["run_operation"]["parameters"]
    workflow, = [b for b in shape["oneOf"] if "changes" in b["properties"]]
    assert "changes" not in offered(first)["run_operation"]["parameters"]["properties"]
    preview = shape["properties"]["changes"]["properties"]["steps"]["items"]
    assert preview["required"] == workflow["properties"]["changes"]["properties"]["steps"]["items"]["required"]
    fields = replies(enabled)[-1]["output"]["proposal_fields"]
    assert fields["required"] == workflow["required"], (
        "Publish every required proposal field with its verified address")
    assert "branch_id" in fields["branches[]"]["required"]


def test_joint_step_receipt_removes_only_the_repeated_index_and_keeps_full_proposal(tmp_path, monkeypatch):
    root, args, _ = selected(tmp_path)
    sent, _, _, _ = exchange(root, monkeypatch, [(CONTRACT, dict(request(args), include_data_schema=True))],
                             [(DETAIL, {"protocol": True})])
    _, focused, restored = sent
    assert len(json.dumps(focused, ensure_ascii=False, separators=(",", ":")).encode()) <= 78000, (
        "Use the inspected contract instead of resending the full method catalog")
    assert set(offered(focused)) < set(offered(restored))
    schema = offered(focused)["run_operation"]["parameters"]
    assert {b["properties"]["operation_id"]["const"] for b in schema["oneOf"]
            if "operation_id" in b["properties"]} == {"operation.multi_step"}
    assert {"intent", "source", "plan_step_id", "request_ref"} <= schema["properties"].keys()
    assert restored["messages"][0]["content"] == chain_agent_protocol(OperationRegistry())
    output = replies(focused)[0]["output"]
    steps = output["contract"]["step_vocabulary"]
    assert set(steps["step_operations"]) == set(STEPS)
    description, = [m["content"] for m in focused["messages"] if m.get("name") == "workbench_workflow_forms"]
    assert steps["ordering"] in description
    assert steps["source"]["semantics"] in description
    assert output["data_schema"]["available"] and output["inspected_address"]


def test_explicit_catalog_request_is_honored_once_then_a_new_contract_can_focus(tmp_path, monkeypatch):
    root, args, _ = selected(tmp_path)
    _, expanded, focused = exchange(root, monkeypatch, [(DETAIL, {"protocol": True})],
                                   [(CONTRACT, dict(request(args), include_data_schema=True))])[0]
    assert expanded["messages"][0]["content"] == chain_agent_protocol(OperationRegistry())
    assert set(offered(focused)) < set(offered(expanded))
    assert step_vocabulary_lines() not in focused["messages"][0]["content"]
    assert set(replies(focused)[-1]["output"]["contract"]["step_vocabulary"]["step_operations"]) == set(STEPS)


def test_offered_proposal_form_feedback_reaches_the_next_request_without_spending_execution_attempts(tmp_path, monkeypatch):
    from tests.test_research_orchestration import compose, goal

    root, args, _ = selected(tmp_path)

    def mixed(**bindings):
        return [("run_operation", {"source": {"run_id": args["run_id"], "node_ref": args["node_id"]},
                                  "operation_id": "operation.multi_step",
                                  "intent": compose(goal("statistical.explore", **bindings))})]

    sent, _, _, repo = exchange(root, monkeypatch, mixed(columns=["balance"]),
                                mixed(operation="summarize_detail", selected_columns=["balance"]))
    errors = [replies(body)[-1] for body in sent[1:]]
    assert [e["error"] for e in errors] == ["tool_not_offered"] * 2, "Keep both original refusals"
    assert all("bounded_recovery" not in e for e in errors), "Do not charge a rejected form as an executed operation"
    assert not any(e.entry_type == "analysis_step_failure" for e in repo.get_branch("chain"))
    fields = errors[0]["error_details"][0]["binding_fields"]
    assert fields["required"] == ["operation"] and "selected_columns" in fields["optional"]
    assert errors[1]["error_details"][0]["example_arguments_patch"] == [{"op": "remove", "path": "/operation_id"}]


def test_draft_catalog_never_points_at_an_unpublished_workflow_schema(tmp_path, monkeypatch):
    root, args, _ = selected(tmp_path)
    step = PlanStep("s", "Explore", ("statistical.explore",))
    PlanStore(root / "workbench").save("chain", Plan("p", 1, "draft", "Explore", (), (step,), ("analyze",)))
    catalog = dict(args, operation_id="operation.multi_step", include_data_schema=True)
    sent, _, _, _ = exchange(root, monkeypatch, [(CONTRACT, catalog)])
    body = sent[-1]
    assert set(offered(body)["run_operation"]["parameters"]["properties"]) == {"source", "intent"}
    view = replies(body)[0]["output"]
    steps = view["contract"]["editable_schema"]["properties"]["steps"]
    assert "items" in steps, "Retain inspected fields when there is no matching declaration on the wire"
    assert "proposal_fields" not in view


def test_bound_catalog_stays_small_without_authorizing_an_uninspected_step(tmp_path, monkeypatch):
    root, args, _ = selected(tmp_path)
    catalog = dict(args, operation_id="operation.multi_step", include_data_schema=True)
    sent, _, _, _ = exchange(root, monkeypatch, [(CONTRACT, catalog)], [(CONTRACT, request(args))],
                             [(DETAIL, {"protocol": True})])
    opening, indexed, detailed, expanded = sent
    assert opening["tools"] == indexed["tools"] and indexed["tools"][:-1] == detailed["tools"][:-1], "Keep the shared tools on a bound catalog read"
    assert opening["messages"][0] == indexed["messages"][0] == detailed["messages"][0]
    assert not any(m.get("name") == "workbench_workflow_forms" for m in indexed["messages"])
    assert any(m.get("name") == "workbench_workflow_forms" for m in detailed["messages"])
    assert expanded["messages"][0]["content"] == chain_agent_protocol(OperationRegistry())
    assert not offered_call({"tool_id": "run_operation", "arguments": {"operation_id": "operation.multi_step"}},
                            offered(indexed), discovery=True)
    result = replies(indexed)[0]
    view = result["output"]
    assert view["data_schema"]["available"] and view["contract"]["step_vocabulary"]["how_to_get_specs"]
    call = {"tool_call_id": "catalog", "tool_id": CONTRACT, "arguments": catalog}

    def mode(payload):
        return _inspected_form(call, {"tool_call_id": "catalog", "name": CONTRACT, "content": json.dumps(payload)})

    assert mode(result) == "catalog"
    alias = dict(catalog, owner_run_id=catalog["run_id"], op_node_id=catalog["node_id"])
    del alias["run_id"], alias["node_id"]
    call["arguments"] = alias
    assert mode(result) == "catalog"
    for bad in (dict(alias, node_ref="other"), {"operation_id": catalog["operation_id"], "include_data_schema": True}):
        call["arguments"] = bad
        assert not mode(result), "Ambiguous addresses cannot activate workflow forms"
    for field in ("owner_run_id", "op_node_id", "active_head_run_id", "operation_version"):
        call["arguments"] = dict(alias, **{field: "stale"})
        assert not mode(result), f"Bind inspected fields to the actual {field}"
    call["arguments"] = catalog
    for change in ({"data_schema": {"available": False}}, {"truncated_sections": ["contract"]},
                   {"inspected_address": {"target": {"run_id": "other", "node_ref": catalog["node_id"]}}}):
        assert not mode(dict(result, output=dict(view, **change)))
    index = view["contract"]["step_vocabulary"]["step_index"]
    index[-1] = index[0]
    assert not mode(result), "An incomplete or stale catalog must not stand in for a registered step list"


@pytest.mark.parametrize("steps", [[], ["unregistered_step"]])
def test_incomplete_contract_restores_full_publication(tmp_path, monkeypatch, steps):
    root, args, _ = selected(tmp_path)
    params = request(args)
    params.pop("step_operation_ids")
    if steps:
        params["step_operation_ids"] = steps
    sent, _, _, _ = exchange(root, monkeypatch, [(CONTRACT, params)])
    assert sent[1]["messages"][0]["content"] == chain_agent_protocol(OperationRegistry())


def test_publication_cache_tracks_live_step_replacement_and_old_protocol(tmp_path, monkeypatch):
    from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS as steps

    _, registry, _ = setup(tmp_path, monkeypatch)

    def project(protocol):
        messages = [{"role": "system", "name": "workbench_agent_protocol", "content": protocol},
                    {"role": "user", "content": "查看方法。"}]
        req = ModelRequest(messages=messages, tools=registry.descriptors())
        return discovery_request(req, 0)[0]

    original = chain_agent_protocol(OperationRegistry())
    assert len(project(original).tools) == 12
    name = next(key for key in steps if key not in STEPS)
    monkeypatch.setitem(steps, name, replace(steps[name], summary="Changed step declaration"))
    revised = chain_agent_protocol(OperationRegistry())
    assert revised != original
    assert len(project(original).tools) == len(registry.descriptors()), "Keep an unmatched recorded protocol intact"
    assert len(project(revised).tools) == 12, "Refresh the discovery projection after a same-name replacement"
    monkeypatch.setitem(steps, "custom.fresh", steps[name])
    assert "custom.fresh" in project(chain_agent_protocol(OperationRegistry())).messages[0]["content"]


def test_bound_workflow_can_be_prepared_after_focused_lookup_without_another_expansion(tmp_path, monkeypatch):
    from tests.test_agent_plan_preflight import _arguments

    monkeypatch.setenv(SWITCH, "1")
    case = design_fixture(tmp_path, monkeypatch, data())
    session, core = case.orchestrator._chain("chain-a")
    attach_protocol(case.repository, session)
    step = {"step_id": "summary", "operation_id": "statistical.explore",
            "spec": {"operation": "summarize", "selected_columns": ["deposits"], "options": {}}}
    args = request(dict(run_id=case.run_id, node_id="stage:source", active_head_run_id=case.run_id))
    proposal = dict(_arguments(case, [step]), prepare_only=True)
    core.adapter = Script([(CONTRACT, dict(args, include_data_schema=True)), ("run_operation", proposal)])
    asyncio.run(core.prompt("预检分组分析。", budget={"max_steps": 2, "timeout_s": 30}))
    responses = [json.loads(e.payload["content"]) for e in case.repository.get_branch(session)
                 if e.payload.get("role") == "tool"]
    assert len(responses) == 2 and responses[0]["ok"] and responses[1]["ok"], responses[-1].get("error")
    assert responses[1]["output"]["proposal_ref"]


@pytest.mark.parametrize("hidden,arguments", [
    ("save_report_version", {}), ("run_operation", {"plan_step_id": "not_activated"}),
])
def test_discovery_cannot_authorize_an_unoffered_call_in_the_same_batch(tmp_path, monkeypatch, hidden, arguments):
    root, _, _ = selected(tmp_path)
    sent, _, _, _ = exchange(root, monkeypatch, [(DETAIL, {"tools": ["save_report_version"]}), (hidden, arguments)])
    assert "save_report_version" not in offered(sent[0])
    read, rejected = replies(sent[1])
    assert read["ok"] and rejected["error"] == "tool_not_offered"
    assert "save_report_version" in offered(sent[1])


def test_long_read_chain_keeps_the_starter_and_scopes_parallel_contracts(tmp_path, monkeypatch):
    root, args, _ = selected(tmp_path)
    read = (SCHEMA, args)
    child = (CONTRACT, dict(args, operation_id=STEPS[0]))
    scoped = [(DETAIL, {"tools": ["inspect_diagnostics"]})]
    node = ("inspect_node_context", args)
    sent, _, _, _ = exchange(root, monkeypatch, [("list_project_datasets", {})], [node], [read, child], [node], scoped)
    first, second, third, focus, again, extra = sent
    assert first["tools"] == second["tools"] == third["tools"]
    assert first["messages"][0] == second["messages"][0] == third["messages"][0] == focus["messages"][0]
    assert first["tools"][:-1] == focus["tools"][:-1]
    assert "changes" in offered(focus)["run_operation"]["parameters"]["properties"]
    assert focus["tools"] == again["tools"] == extra["tools"][:-1]
    assert set(offered(extra)) - set(offered(first)) == {"inspect_diagnostics"}


def test_workflow_form_does_not_authorize_other_mutations(tmp_path, monkeypatch):
    root, args, _ = selected(tmp_path)
    sent, _, _, _ = exchange(root, monkeypatch, [(CONTRACT, request(args))],
                             [("run_operation", {"operation_id": "graph.fork"})])
    assert replies(sent[-1])[-1]["error"] == "tool_not_offered"
    assert "target with changes" in replies(sent[-1])[-1]["error_details"][0]["message"]
    assert 'inspect_request_details(tools=["run_operation"])' in replies(sent[-1])[-1]["error_details"][0]["message"], (
        "Name the scoped lookup for a standalone operation instead of redirecting it into a workflow")
    assert sent[1]["tools"] == sent[2]["tools"]


def test_requesting_only_proposals_restores_no_unrelated_tools(tmp_path, monkeypatch):
    root, _, _ = selected(tmp_path)
    first, expanded = exchange(root, monkeypatch, [(DETAIL, {"tools": ["run_operation"]})])[0]
    assert first["messages"][0] == expanded["messages"][0]
    assert first["tools"][:-1] == expanded["tools"][:-1] and len(expanded["tools"]) == len(first["tools"])
    run = offered(expanded)["run_operation"]
    assert "graph.fork creates" in run["description"] and "fit_ref" in run["parameters"]["properties"]


def test_requesting_the_protocol_recovers_all_tools_without_an_extra_lookup(tmp_path, monkeypatch):
    root, _, _ = selected(tmp_path)
    sent, registry, _, _ = exchange(root, monkeypatch, [(DETAIL, {"protocol": True})])
    assert len(sent) == 2 and replies(sent[1])[0]["ok"]
    assert len(sent[0]["tools"]) < len(sent[1]["tools"]) == len(registry.descriptors())
    assert sent[1]["messages"][0]["content"] == chain_agent_protocol(OperationRegistry())


def test_discovery_cannot_replace_a_mandatory_plan(tmp_path, monkeypatch):
    sent, _, _, _ = exchange(tmp_path, monkeypatch, initial=True)
    assert set(offered(sent[0])) == {"update_plan"}


def test_parallel_reads_do_not_activate_deferred_tools(tmp_path, monkeypatch):
    root, args, _ = selected(tmp_path)
    sent, registry, _, _ = exchange(root, monkeypatch, [(SCHEMA, args), ("inspect_diagnostics", args)])
    assert all(registry.is_read_only(tool) for tool in (SCHEMA, "inspect_diagnostics"))
    allowed, deferred = replies(sent[1])
    assert allowed["ok"] and deferred["error"] == "tool_not_offered"


class Script(Adapter):
    def __init__(self, calls):
        super().__init__()
        self.calls = calls

    async def stream(self, request):
        self.requests.append(request)
        name, args = self.calls[len(self.requests) - 1]
        call = {"tool_call_id": f"call-{len(self.requests)}", "tool_id": name, "arguments": args}
        yield ModelStreamEvent.tool_call_delta(request.request_id, call)
        yield ModelStreamEvent.done(request.request_id, "tool_calls")


def attach_protocol(repo, session):
    repo.append(session, "custom_message", {"name": "workbench_agent_protocol", "audience": "model",
                                             "content": chain_agent_protocol(OperationRegistry())})


def test_scope_rechecks_joint_read_permission_after_the_request(tmp_path, monkeypatch):
    from workbench.agent.permissions import PermissionClass, Rule, Rules

    monkeypatch.setenv(SWITCH, "1")
    case = design_fixture(tmp_path, monkeypatch, data())
    session, core = case.orchestrator._chain("chain-a")
    attach_protocol(case.repository, session)

    class Revoke(Adapter):
        async def stream(self, request_body):
            if self.requests:
                async for event in super().stream(request_body):
                    yield event
                return
            self.requests.append(request_body)
            case.orchestrator.permission_rules = Rules(deny=(Rule(PermissionClass.READ, SCHEMA),))
            args = request(dict(run_id=case.run_id, node_id="stage:source", active_head_run_id=case.run_id))
            call = {"tool_call_id": "read", "tool_id": CONTRACT, "arguments": dict(args, include_data_schema=True)}
            yield ModelStreamEvent.tool_call_delta(request_body.request_id, call)
            yield ModelStreamEvent.done(request_body.request_id, "tool_calls")

    core.adapter = Revoke()
    asyncio.run(core.prompt("查看数据和方法限制。", budget={"max_steps": 3, "timeout_s": 30}))
    first, expanded = core.adapter.requests
    assert len(first.tools) < len(expanded.tools)
    receipt = json.loads(expanded.messages[-1]["content"])
    assert not receipt["ok"] and SCHEMA in str(receipt) and "deposits" not in str(receipt)


@pytest.mark.parametrize("expanded", [False, True])
def test_discovery_survives_restart_and_cannot_expand_during_recovery(tmp_path, monkeypatch, expanded):
    root, _, _ = selected(tmp_path / "read")
    _, registry, _ = setup(root, monkeypatch)
    monkeypatch.setenv(SWITCH, "1")

    def open_core(adapter, create=False):
        core, store, repo = restart(tmp_path, adapter, runtime=Runtime(tmp_path), create=create)
        core.tools = registry.descriptors()
        if expanded:
            core.tools = [t for t in core.tools if t["tool_id"] != "save_report_version"]
        if create:
            attach_protocol(repo, "session-a")
            if expanded:
                repo.append("session-a", "message", {"role": "user", "content": "Earlier question"})
                repo.append("session-a", "message", {"role": "assistant", "content": "Earlier answer"})
        return core, store

    async def crash(*args, **kwargs):
        raise ProcessLost()

    async def scenario():
        core, store = open_core(Script([("save_report_version", {})]), True)
        monkeypatch.setattr(core, "_finish_assistant", crash)
        with pytest.raises(ProcessLost):
            await core.prompt("查看数据。", budget={"max_steps": 3, "timeout_s": 30})
        [interrupted] = store.list_active()
        monkeypatch.delenv(SWITCH)
        with pytest.raises(TurnRecoveryRequired, match="runtime contract"):
            await open_core(Adapter())[0].resume(interrupted.turn_id)
        monkeypatch.setenv(SWITCH, "1")
        adapter = Adapter()
        await open_core(adapter)[0].resume(interrupted.turn_id)
        assert not (tmp_path / "effects.txt").exists()
        assert json.loads(adapter.requests[0].messages[-1]["content"])["error"] == "tool_not_offered"

    asyncio.run(scenario())


def test_discovery_submits_a_bound_research_design_without_expanding_or_skipping_review(tmp_path, monkeypatch):
    monkeypatch.setenv(SWITCH, "1")
    case = design_fixture(tmp_path, monkeypatch, data())
    session, core = case.orchestrator._chain("chain-a")
    attach_protocol(case.repository, session)
    source = {"run_id": case.run_id, "node_ref": "stage:source"}
    core.adapter = Script([(SCHEMA, dict(run_id=case.run_id, node_id="stage:source", active_head_run_id=case.run_id)),
                           ("run_operation", {"source": source, "intent": DID})])
    asyncio.run(core.prompt("比较两组在两个时期的变化。", budget={"max_steps": 3, "timeout_s": 30}))
    first, proposal = core.adapter.requests
    assert first.tools == proposal.tools and len(first.tools) < len(core.tools)
    outputs = [json.loads(e.payload["content"]) for e in case.repository.get_branch(session)
               if e.payload.get("role") == "tool"]
    assert outputs[0]["ok"] and outputs[1]["ok"], outputs[-1].get("error")
    assert outputs[1]["output"]["requires_confirmation"]
    assert outputs[1]["output"]["proposal"]["preconditions"]["research"]["intent"]["design"] == DID["design"]


def test_continue_after_failed_discovery_starts_scoped_without_restoring_a_workflow(tmp_path, monkeypatch):
    repo, registry, _ = setup(tmp_path, monkeypatch)
    call = {"tool_id": "run_operation", "tool_call_id": "retry", "arguments": {"operation_id": "operation.multi_step"}}
    for message in (
        {"role": "user", "content": "Review data"},
        {"role": "assistant", "content": "", "tool_calls": [call], "discovery": "workflow"},
        {"role": "tool", "name": "run_operation", "tool_call_id": "retry", "content": '{"ok":false}'},
        {"role": "assistant", "stop_reason": "error", "error": "analysis_recovery_limit", "content": "Stopped"},
    ):
        repo.append("chain", "message", {**message, "command_id": "old"})
    repo.append("chain", "message", {"role": "user", "content": "请继续分析", "command_id": "next"})
    snapshot = ContextBuilder(repo).build("chain")
    req = ModelRequest(messages=snapshot.messages,
                       tools=[t for t in registry.descriptors() if t["tool_id"] != "inspect_operation_artifact"])
    scoped, mode = discovery_request(req, 0, recovery_followup=snapshot.recovery_followup)
    offered = {t["tool_id"] for t in scoped.tools}
    assert mode is True and "inspect_completed_operations" in offered and len(offered) <= 13
    assert "inspect_operation_artifact" not in offered and not offered_call(call, offered, discovery=mode)
    assert not discovery_request(replace(req, full_workflow_protocol=True), 0, recovery_followup=True)[1]
    assert not discovery_request(replace(req, messages=[*req.messages[:-2],
        dict(req.messages[-2], tool_call_id="unpaired"), req.messages[-1]]), 0, recovery_followup=True)[1]


def test_duplicate_selector_cannot_replace_a_missing_workflow_form(tmp_path, monkeypatch):
    from workbench.agent.progressive import workflow_form_conflict

    _, registry, _ = setup(tmp_path, monkeypatch)
    run = registry.catalog()["run_operation"]
    mixed = {"source": {}, "operation_id": "operation.multi_step", "changes": {}}
    assert workflow_form_conflict(mixed, [run], {})
    branches = run["input_schema"]["oneOf"]
    plan = next(b for b in branches if b["required"] == ["plan_step_id"])
    branches[branches.index(plan)] = next(b for b in branches if b["required"] == ["request_ref"])
    assert not workflow_form_conflict(mixed, [run], {}), "Require each published selector exactly once"
