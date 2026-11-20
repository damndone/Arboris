"""The request seen at the HTTP transport, with the real policy and no network."""
import asyncio
import json

import httpx

from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.model import OpenAICompatibleModelAdapter
from workbench.agent.operations import OperationRegistry
from workbench.agent.protocol import chain_agent_protocol
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.toolsets import build_chain_tool_registry
from workbench.egress import egress_project, policy_path
from workbench.llm import client
from workbench.llm.config import LLMConfig


def setup(project, monkeypatch, session="chain", *, respond=None, first_plan=False):
    repo = JsonlSessionRepository(project / "workbench")
    repo.create_session(session, chain_id=session, role="chain")
    ops = OperationRegistry()
    ctx_tools = NodeOperationContextProvider(project).tool_definitions(chain_id=session, session_id=session)
    def unused(args, ctx):
        raise AssertionError("a request detail lookup must never execute an operation")
    registry = build_chain_tool_registry(context_tools=ctx_tools, proposal_tool_schema=ops.proposal_tool_schema,
        update_plan=unused, run_operation=unused, plan_analysis=unused, inspect_analysis_completion=unused)
    repo.append(session, "custom_message", {"name": "workbench_agent_protocol", "audience": "model",
                                            "content": chain_agent_protocol(ops)})
    bodies = []
    def reply(request):
        bodies.append(json.loads(request.content))
        delta, reason = respond(bodies) if respond else ({"content": "Recorded."}, "stop")
        response = {"choices": [{"delta": delta, "finish_reason": reason}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1}}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="data: " + json.dumps(response) + "\n\ndata: [DONE]\n\n")
    monkeypatch.setattr(client, "_async_client_factory", lambda config: httpx.AsyncClient(
        transport=httpx.MockTransport(reply), event_hooks={"request": [client._agent_request_hook]}))
    config = LLMConfig("https://integrate.api.nvidia.com/v1", "offline", "nvidia/nemotron-3-ultra-550b-a55b",
                       provider_id="nvidia", reasoning_efforts=("high",))
    core = AgentCore(repo, AgentEventStream(repo.root), OpenAICompatibleModelAdapter(config),
                     session_id=session, tools=registry.descriptors(), tool_runtime=registry)
    if first_plan:
        core.initial_plan_context = lambda question: "Draft the plan for this bound source."
    def ask(text):
        with egress_project(project):
            asyncio.run(core.prompt(text, budget={"max_steps": 3, "timeout_s": 300}))
        return bodies[-1]
    return repo, registry, ask


def append_result(repo, session, name, call_id, output):
    repo.append(session, "message", {"role": "assistant", "content": "", "tool_calls": [
        {"tool_id": name, "tool_call_id": call_id, "arguments": {}}]})
    payload = {"ok": True, "error": None, "output": output}
    return repo.append(session, "message", {"role": "tool", "tool_call_id": call_id, "name": name,
                                            "content": json.dumps(payload, sort_keys=True)})


def offered(body):
    return {t["function"]["name"]: t["function"] for t in body["tools"]}


def test_wire_offers_every_action_with_large_schemas_on_demand(tmp_path, monkeypatch):
    repo, registry, ask = setup(tmp_path, monkeypatch)
    body = ask("Inspect the model.")
    published = offered(body)
    assert "inspect_request_details" in published
    assert set(published) == {d["tool_id"] for d in registry.descriptors()}
    run = next(d for d in registry.descriptors() if d["tool_id"] == "run_operation")
    assert "oneOf" in run["input_schema"] and "oneOf" not in published["run_operation"]["parameters"]
    assert set(published["run_operation"]["parameters"]["properties"]) == set(run["input_schema"]["properties"])
    assert "inspect_operation_contract" in body["messages"][0]["content"]
    assert len(body["messages"][0]["content"]) < len(chain_agent_protocol(OperationRegistry())) // 2
    ack = request_details(repo, registry, tools=["run_operation"])
    assert ack.ok
    loaded = ask("Use the requested contract.")
    assert offered(loaded)["run_operation"]["parameters"] == run["input_schema"]


def request_details(repo, registry, session="chain", **selection):
    call = {"tool_id": "inspect_request_details", "tool_call_id": "details", "arguments": selection}
    consent = {"request_tool_names": [t["tool_id"] for t in registry.descriptors()]}
    result = asyncio.run(registry.execute(call, session_id=session, metadata=consent))
    repo.append(session, "message", {"role": "assistant", "content": "", "tool_calls": [call]})
    repo.append(session, "message", {"role": "tool", "name": call["tool_id"], "tool_call_id": "details",
                                     "content": json.dumps(result.to_payload(), sort_keys=True)})
    return result


def test_receipt_is_bound_to_branch_and_reapplies_original_content_policy(tmp_path, monkeypatch):
    repo, registry, ask = setup(tmp_path, monkeypatch)
    output = {"run_id": "run-A", "model_id": "fit-A", "coefficients":
              [{"term": f"term-{i}", "estimate": i/11} for i in range(250)], "private_tail": "last-evidence-value"}
    entry = append_result(repo, "chain", "inspect_project_model_coefficients", "fit", output)
    first = ask("Review evidence.")
    def receipt(body):
        return json.loads(next(m["content"] for m in body["messages"] if m.get("tool_call_id") == "fit"))
    summary = receipt(first)
    assert "result_ref" in summary
    assert "last-evidence-value" not in json.dumps(summary)
    assert "run-A" in json.dumps(summary) and "fit-A" in json.dumps(summary)
    ref = summary["result_ref"]
    assert request_details(repo, registry, references=[ref]).ok
    assert receipt(ask("Read the selected evidence."))["output"] == output
    assert json.loads(entry.payload["content"])["output"] == output

    policy = policy_path(tmp_path)
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(json.dumps({"version": 1, "providers": {"remote": {"allow": ["workbench_state"]}}}))
    assert request_details(repo, registry, references=[ref]).ok
    hidden = ask("Continue under the new policy.")
    assert receipt(hidden)["egress_withheld"]
    assert "last-evidence-value" not in json.dumps(hidden)
    repo.create_session("other", chain_id="other", role="chain")
    assert not request_details(repo, registry, session="other", references=[ref]).ok
    assert not request_details(repo, registry, tools=["unregistered_tool"]).ok


def test_changed_focus_appends_after_previous_request(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    def focus(value):
        repo.append("chain", "custom_message", {"name": "workbench_agent_focus", "content": value, "audience": "model"})
    focus("First active run.")
    old = ask("Study the first run.")
    focus("Second active run.")
    new = ask("Use my new selection.")
    assert new["messages"][:len(old["messages"])] == old["messages"]
    assert [m["content"] for m in new["messages"] if m.get("name") == "workbench_agent_focus"] == [
        "First active run.", "Second active run."]


def test_unknown_tool_content_stays_withheld(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    append_result(repo, "chain", "unknown_action", "unknown", {"result": "unclassified-marker" * 500})
    body = ask("What is known?")
    assert "unclassified-marker" not in json.dumps(body)
    assert any("egress_withheld" in m.get("content", "") for m in body["messages"])


def test_compact_protocol_can_restore_builtin_guidance_but_keeps_project_instructions(tmp_path, monkeypatch):
    repo, registry, ask = setup(tmp_path, monkeypatch)
    original = chain_agent_protocol(OperationRegistry())
    custom = "\nProject rule: retain the registered sampling strata."
    repo.append("chain", "custom_message", {"name": "workbench_agent_protocol",
                                          "audience": "model", "content": original + custom})
    body = ask("Inspect the methods.")
    brief = body["messages"][0]["content"]
    assert len(brief.encode()) < 12_000
    assert brief.endswith(custom)
    assert request_details(repo, registry, protocol=True).ok
    assert ask("Read the full rules.")["messages"][0]["content"] == original + custom


def test_tool_contracts_remain_callable_and_index_fits_the_initial_request(tmp_path, monkeypatch):
    repo, registry, ask = setup(tmp_path, monkeypatch)
    initial = ask("List available actions.")
    tools = initial["tools"]
    assert len(json.dumps(tools, separators=(",", ":"), ensure_ascii=False).encode()) < 13_000
    for tool in tools:
        fn = tool["function"]
        full = next(d for d in registry.descriptors() if d["tool_id"] == fn["name"])
        for field in full["input_schema"].get("properties", {}):
            assert field in fn["parameters"].get("properties", {}) or field in fn.get("description", "")


def test_same_session_ids_in_project_copies_cannot_share_result_references(tmp_path, monkeypatch):
    from shutil import copytree
    from workbench.agent.request_details import resolve_references
    from workbench.agent.tools import ToolVisibleError
    import pytest

    source = tmp_path / "one"
    repo, _, ask = setup(source, monkeypatch)
    entry = append_result(repo, "chain", "inspect_data_schema", "read", {"columns": ["x"] * 2000})
    result = ask("Identify the fields.")
    ref = json.loads(next(m["content"] for m in result["messages"] if m.get("tool_call_id") == "read"))["result_ref"]
    clone = tmp_path / "two"
    copytree(source / "workbench" / "agent-sessions", clone / "workbench" / "agent-sessions")
    other = JsonlSessionRepository(clone / "workbench", create=False)
    with pytest.raises(ToolVisibleError):
        resolve_references(other, "chain", [ref], {"inspect_data_schema"})
    with pytest.raises(ToolVisibleError):
        resolve_references(repo, "chain", [ref], {"calculate"})
    repo.rewind("chain", entry.parent_ref)
    with pytest.raises(ToolVisibleError):
        resolve_references(repo, "chain", [ref], {"inspect_data_schema"})


def test_restoring_a_compacted_receipt_requires_original_tool_call_and_current_authority(tmp_path, monkeypatch):
    import pytest
    from workbench.agent.context import ContextSnapshot
    from workbench.agent.request_details import request_messages, resolve_references, result_reference
    from workbench.agent.tools import ToolVisibleError
    from workbench.agent.model import _to_openai_wire_messages
    from workbench.egress import guard_outgoing_messages

    repo, registry, ask = setup(tmp_path, monkeypatch)
    payload = {"rows": [["private-cell"] * 300]}
    # The WAL contains a receipt with an inconsistent tool name. Replaying it
    # as a lower-class schema tool would change the data-sharing decision.
    repo.append("chain", "message", {"role": "assistant", "content": "", "tool_calls": [
        {"tool_id": "show_dataset_rows", "tool_call_id": "misspelled", "arguments": {}}]})
    malformed = repo.append("chain", "message", {"role": "tool", "tool_call_id": "misspelled",
        "name": "inspect_data_schema", "content": json.dumps({"ok": True, "output": payload})})
    fake = result_reference(str(repo.root.resolve()), "chain", malformed.entry_id,
                            "inspect_data_schema", malformed.payload["content"])
    with pytest.raises(ToolVisibleError):
        resolve_references(repo, "chain", [fake], {"inspect_data_schema", "show_dataset_rows"})

    source = append_result(repo, "chain", "show_dataset_rows", "rows", payload)
    rowref = result_reference(str(repo.root.resolve()), "chain", source.entry_id,
                              "show_dataset_rows", source.payload["content"])
    selection = request_details(repo, registry, references=[rowref])
    assert selection.ok
    assert "private-cell" not in json.dumps(selection.to_payload())
    view = request_messages(ContextSnapshot([], "", []), repo, "chain", {"show_dataset_rows"}, {rowref})
    with egress_project(tmp_path):
        wire = guard_outgoing_messages(_to_openai_wire_messages(view), base_url="https://offline.invalid")
    assert "private-cell" not in json.dumps(wire)
    assert json.loads(wire[-1]["content"])["content_class"] == "rows"
    assert not request_messages(ContextSnapshot([], "", []), repo, "chain", {"calculate"}, {rowref})


def test_large_results_keep_actionable_approval_and_failure_evidence(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    pending = {"requires_confirmation": True, "confirmation_reason": "Ask requires review.",
               "proposal": {"proposal_id": "p-before-review", "status": "pending", "changes": ["description"] * 300}}
    append_result(repo, "chain", "run_operation", "pending", pending)
    error = {"status": "needs_target_decision", "recovery": {"user_decision_required": True,
             "options": ["choose source", "choose outcome"]}, "details": ["source datum"] * 300}
    append_result(repo, "chain", "run_operation", "target-choice", error)
    actual = {m["tool_call_id"]: json.loads(m["content"]) for m in ask("Review status.")["messages"]
              if m["role"] == "tool"}
    assert actual["pending"]["output"]["requires_confirmation"] is True
    assert actual["pending"]["output"]["proposal"]["status"] == "pending"
    assert actual["target-choice"]["output"] == error


def test_tool_removed_from_active_scope_cannot_reveal_its_old_receipt(tmp_path, monkeypatch):
    from workbench.agent.context import ContextBuilder
    from workbench.agent.request_details import request_messages
    from workbench.agent.model import _to_openai_wire_messages
    from workbench.egress import guard_outgoing_messages

    repo, _, _ = setup(tmp_path, monkeypatch)
    append_result(repo, "chain", "inspect_data_schema", "old-source", {"field": "scoped-secret"})
    view = request_messages(ContextBuilder(repo).build("chain"), repo, "chain", {"calculate"}, set())
    with egress_project(tmp_path):
        outgoing = guard_outgoing_messages(_to_openai_wire_messages(view), base_url="https://offline.invalid")
    assert "scoped-secret" not in json.dumps(outgoing)
    assert json.loads(outgoing[-1]["content"])["request_evidence_unavailable"]


def test_registered_reader_expands_only_the_requested_schema_through_the_live_turn_loop(tmp_path, monkeypatch):
    def respond(bodies):
        if len(bodies) == 1:
            return {"tool_calls": [{"index": 0, "id": "show-form", "type": "function", "function": {
                "name": "inspect_request_details", "arguments": json.dumps({"tools": ["run_operation"]})}}]}, "tool_calls"
        return {"content": "Ready."}, "stop"
    repo, registry, ask = setup(tmp_path, monkeypatch, respond=respond)
    body = ask("Check the exact operation form.")
    assert "oneOf" in offered(body)["run_operation"]["parameters"]
    receipt = next(m for m in body["messages"] if m.get("tool_call_id") == "show-form")
    assert json.loads(receipt["content"])["output"]["tools"] == ["run_operation"]
    assert not any(e.payload.get("name") == "run_operation" for e in repo.get_branch("chain"))


def test_forced_plan_phase_does_not_offer_or_dispatch_the_request_reader(tmp_path, monkeypatch):
    def respond(bodies):
        assert set(offered(bodies[-1])) == {"update_plan"}
        if len(bodies) == 1:
            return {"tool_calls": [{"index": 0, "id": "ineligible", "type": "function", "function": {
                "name": "inspect_request_details", "arguments": '{"tools":["run_operation"]}'}}]}, "tool_calls"
        return {"content": "Ready."}, "stop"
    repo, _, ask = setup(tmp_path, monkeypatch, respond=respond, first_plan=True)
    ask("Make a draft plan.")
    receipt = next(e for e in repo.get_branch("chain") if e.payload.get("name") == "inspect_request_details")
    assert json.loads(receipt.payload["content"])["error"] == "initial_plan_tool_not_offered"


def test_auto_and_ask_share_the_same_static_protocol_before_focus(tmp_path, monkeypatch):
    _, _, ask = setup(tmp_path / "ask", monkeypatch)
    ask_body = ask("Draft a plan.")
    _, _, auto = setup(tmp_path / "auto", monkeypatch, first_plan=True)
    auto_body = auto("Draft a plan.")
    assert set(offered(auto_body)) == {"update_plan"}
    assert auto_body["messages"][0] == ask_body["messages"][0]


def test_registered_diagnostic_verification_warnings_survive_request_summaries(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    diagnostics = {"diagnostics": {"evidence_verification": "Registered risk could not be verified.",
        "registered_risks": [{"status": "unavailable", "reason": "The companion digest differs."}],
        "contract_warnings": ["Design assumption not verified."]},
        "omitted_sections": ["registered risk projection"], "node": {"description": "metadata " * 300}}
    append_result(repo, "chain", "inspect_diagnostics", "risk", diagnostics)
    advisory = {"design": {"warnings": ["The cluster count is low."]}, "table": ["details"] * 300}
    append_result(repo, "chain", "inspect_design_advisories", "advisory", advisory)
    public = {m["tool_call_id"]: json.loads(m["content"]) for m in ask("Which risks were verified?")["messages"]
              if m["role"] == "tool"}
    assert public["risk"]["output"] == diagnostics
    assert public["advisory"]["output"] == advisory
