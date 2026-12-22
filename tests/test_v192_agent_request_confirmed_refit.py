"""A confirmed fit's derivation is usable from the next Ask request."""
import json

import pytest

from tests.test_v192_agent_request_projection import request_details, setup
from workbench.agent.context import ContextBuilder
from workbench.agent.operation_outcome import outcome_text
from workbench.agent.prefetch_design import focused_fit_recovery
from workbench.agent.request_details import request_messages
from workbench.agent.session import JsonlSessionRepository
from workbench.canonical import sha256_canonical
from workbench.egress import EgressPolicy, save_policy


def recorded_fit():
    return {
        "proposal_id": "proposal-fit", "operation_id": "model.rerun", "status": "completed",
        "produced_run_id": "derived", "conversation_head_run_id": "original",
        "model_nodes": {"model:probit_1": {"node_hash": "observed"}},
        "model_estimates": {"models": [{"run_id": "derived", "model_id": "probit_1",
            "evidence_ref": {"run_id": "derived", "model_id": "probit_1",
                             "binding_status": "registered", "artifact_id": "registered-fit-42",
                             "completion_ref": {"run_id": "derived", "artifact_id": "registered-fit-42"}},
            "coefficients": [{"term": "private-estimate", "estimate": 0.25}] * 24}]},
        "delivery": {"status": "partial", "missing": ["effect:exposure"], "next_step": "Check the requested effect."},
    }


@pytest.mark.parametrize("registered", [True, False])
def test_confirmed_receipt_exposes_exact_reader_scope_and_only_registered_artifact(tmp_path, monkeypatch, registered):
    repo, _, ask = setup(tmp_path, monkeypatch)
    facts = recorded_fit()
    if not registered:
        facts["model_estimates"]["models"][0]["evidence_ref"]["run_id"] = "unrelated-run"
    repo.append("chain", "custom_message", {"message_type": "agent_operation_result", "audience": "model",
             "name": "workbench_operation_result", "content": outcome_text(facts), "metadata": facts})
    body = ask("Continue the approved fit.")
    message = next(m for m in body["messages"] if m.get("name") == "workbench_operation_result")
    receipt = json.loads(message["content"])
    assert receipt["read_scope_at_confirmation"]["active_head_run_id"] == "original"
    assert receipt["read_scope_at_confirmation"]["owner_run_id"] == "derived"
    node, = receipt["models"]
    assert node["op_node_id"] == "model:probit_1"
    assert node.get("artifact_id") == ("registered-fit-42" if registered else None)
    assert receipt["delivery"]["missing"] == ["effect:exposure"]
    assert "result_ref" in receipt and "private-estimate" not in message["content"]


@pytest.mark.parametrize("field", ["produced_run_id", "artifact_id"])
def test_refit_source_changes_cannot_assign_the_old_numbers_to_a_new_result(tmp_path, monkeypatch, field):
    repo, registry, ask = setup(tmp_path, monkeypatch)
    facts = recorded_fit()
    model = facts["model_estimates"]["models"][0]
    (facts if field == "produced_run_id" else model)[field] = "other"
    repo.append("chain", "custom_message", {"message_type": "agent_operation_result", "audience": "model",
                "name": "workbench_operation_result", "content": outcome_text(recorded_fit()), "metadata": facts})
    for answered in (False, True):
        content = next(m["content"] for m in ask("Read the fit.", answered=answered)["messages"]
                       if m.get("name") == "workbench_operation_result")
        assert "private-estimate" not in content and "registered-fit-42" not in content
        if answered and "result_ref" in content:
            assert request_details(repo, registry, references=[json.loads(content)["result_ref"]]).ok
            assert "private-estimate" not in json.dumps(ask("Read the original result."))


def test_full_receipt_can_be_restored_and_a_fork_keeps_its_own_scope(tmp_path, monkeypatch):
    from tests.test_v192_agent_request_projection import request_details
    from workbench.agent.context import ContextBuilder
    from workbench.agent.request_details import request_messages
    from workbench.agent.session import EntryRef

    repo, registry, ask = setup(tmp_path, monkeypatch)
    facts = recorded_fit()
    content = outcome_text(facts)
    entry = repo.append("chain", "custom_message", {
        "message_type": "agent_operation_result", "audience": "model",
        "name": "workbench_operation_result", "content": content, "metadata": facts,
    })
    messages = ask("Read the confirmed fit.")["messages"]
    summary = json.loads(next(m["content"] for m in messages if m.get("name") == "workbench_operation_result"))
    assert request_details(repo, registry, references=[summary["result_ref"]]).ok
    restored = ask("Read the referenced evidence.")["messages"]
    assert next(m["content"] for m in restored if m.get("name") == "workbench_operation_result") == content

    repo.create_session("fork", chain_id="fork", role="chain", inherited_parent_ref=EntryRef("chain", entry.entry_id))
    snapshot = ContextBuilder(repo).build("fork")
    projected = request_messages(snapshot, repo, "fork", set(), set())
    inherited = next(m for m in projected if m.get("name") == "workbench_operation_result")
    assert "read_scope_at_confirmation" not in inherited["content"]
    assert not snapshot.confirmed_fits


def test_first_followup_uses_only_the_confirmed_term_and_rechecks_the_registered_bytes(tmp_path, monkeypatch):
    import asyncio
    from pathlib import Path
    from fastapi.testclient import TestClient
    from scripts.agent_eval.runner import _confirm
    from tests.test_agent_routes import _config
    from tests.test_progressive_disclosure import SWITCH
    from workbench.agent.context import ContextBuilder
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.events import AgentEventStream
    from workbench.agent.initial_plan_facts import confirmed_term_evidence
    from workbench.agent.model import ModelStreamEvent, OpenAICompatibleModelAdapter, provider_request_parts
    from workbench.agent.orchestrator import WorkbenchOrchestrator
    from workbench.agent.permissions import PermissionClass, Rule, Rules
    from workbench.agent.protocol import step_vocabulary_lines
    from workbench.agent.request_details import request_messages
    from workbench.agent.runtime_adapter import headless_runtime_scope
    from workbench.agent.session import JsonlSessionRepository
    from workbench.app import app
    from workbench.cli_agent import continue_headless, run_headless
    from workbench.egress import EgressPolicy, egress_project, save_policy
    from workbench.llm.client import _chat_request_payload
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    monkeypatch.setenv(SWITCH, "1")
    root = create_project(tmp_path, "prior").root
    head = run_workflow(root, [Path(__file__).parent / "fixtures/postestimation/data.csv"], mode="auto",
                        model_type="ols", y="yb", x=["x1", "x2"])["run_id"]
    sent = []
    offered = []

    class Reader(OpenAICompatibleModelAdapter):
        defer_request_start = False

        async def stream(self, request):
            messages, tools = provider_request_parts(request, reasoning_source=None)
            with egress_project(root):
                body = _chat_request_payload(messages, self.config, tools)
            sent.append(body["messages"])
            offered.append(len(body["tools"]))
            if len(sent) == 1:
                name, args = "inspect_operation_contract", {"operation_id": "model.rerun", "owner_run_id": head,
                    "active_head_run_id": head, "op_node_id": "model:ols_1"}
            elif len(sent) == 2:
                result = json.loads(next(m["content"] for m in reversed(messages) if m["role"] == "tool"))["output"]
                name, args = "run_operation", {"operation_id": "model.rerun", "changes": {"model_type": "logit"},
                    **result["inspected_address"], "evidence_refs": [], "expected_effect": [], "risks": []}
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "Checked.")
                yield ModelStreamEvent.done(request.request_id)
                return
            yield ModelStreamEvent.tool_call_delta(request.request_id, {
                "tool_id": name, "tool_call_id": f"read-{len(sent)}", "arguments": args})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    def last_result():
        return next(m["content"] for m in reversed(sent[-1]) if m.get("name") == "workbench_operation_result")

    with headless_runtime_scope(adapter_factory=Reader, config=_config()), TestClient(app) as client:
        session = client.post("/agent/sessions", params={"project_root": str(root)}, json={
            "role": "chain", "chain_id": f"run:{head}", "run_id": head,
            "focus": {"kind": "node", "id": "model:ols_1", "run_id": head, "label": "OLS"}}).json()["session_id"]
        options = {"mode": "ask", "execution_policy": "proposal_only", "on_event": lambda _: None}
        def ask(text):
            return asyncio.run(run_headless(root, text, session_id=session, **options))
        proposal, = ask("请把所选模型改成 Logit。")["pending_proposals"]
        assert _confirm(client, root, session, head, proposal)["status"] == "completed"
        asyncio.run(continue_headless(root, session, **options))
        assert offered[-1] == offered[1] > 12
        assert step_vocabulary_lines() not in sent[-1][0]["content"], (
            "Continue with the focused step index and all readers after a completed operation")
        original = json.loads(last_result().split("\nmodel_estimates: ")[1].splitlines()[0])["models"][0]
        question = "刚才估计的 x1 系数和标准误是多少？"
        before = len(sent)
        ask(question)
        assert len(sent) == before + 1 and offered[-1] == 12 and "\nmodel_estimates: " in last_result(), (
            "Retain verified term evidence on the first follow-up without requesting another lookup")
        model, = json.loads(last_result().split("\nmodel_estimates: ")[1].splitlines()[0])["models"]
        assert model["coefficients"] == [row for row in original["coefficients"] if row["term"] == "x1"]
        assert model["evidence_ref"] == original["evidence_ref"]
        assert model["covariance"] == original["covariance"]

    repo = JsonlSessionRepository(root / "workbench", create=False)
    orch = WorkbenchOrchestrator(repo, AgentEventStream(repo.root), main_session_id="agent_main",
                                 context_provider=NodeOperationContextProvider(root))
    snapshot = ContextBuilder(repo).build(session, chronological_state=True)
    prior = request_messages(snapshot, repo, session, set(), set())
    def lookup(text=question):
        return confirmed_term_evidence(orch, f"run:{head}", session, [*prior, {"role": "user", "content": text}],
                                       config=_config())
    assert lookup() and lookup("刚才 x10 的系数是多少？") is None
    assert lookup("What was the standard error for x1 in the previous fit?")
    assert lookup("刚才 x1 的平均值是多少？") is None
    assert lookup("计算 x1 在另一个模型中的系数。") is None
    assert lookup("Fit a model using x1.") is None
    assert confirmed_term_evidence(orch, "run:other", session, [*prior, {"role": "user", "content": question}],
                                   config=_config()) is None
    orch.permission_rules = Rules(deny=(Rule(PermissionClass.READ, "inspect_project_model_coefficients"),))
    assert lookup() is None
    orch.permission_rules = Rules()
    save_policy(root, EgressPolicy(providers={_config().provider_id: frozenset({"workbench_state"})}))
    assert lookup() is None
    save_policy(root, EgressPolicy(columns={"yb": "restricted"}))
    assert lookup() is None
    save_policy(root, EgressPolicy())
    assert lookup()
    path = root / "runs" / original["run_id"] / "model_results" / (original["model_id"] + ".json")
    path.write_bytes(path.read_bytes() + b" ")
    assert lookup() is None


def test_model_context_keeps_original_receipt_while_provider_obeys_current_policy(tmp_path, monkeypatch):
    repo, registry, ask = setup(tmp_path, monkeypatch)
    facts = recorded_fit()
    content = outcome_text(facts)
    name = "workbench_operation_result"
    repo.append("chain", "custom_message", {"message_type": "agent_operation_result", "audience": "model",
             "name": name, "content": content, "metadata": facts})
    internal = request_messages(ContextBuilder(repo).build("chain"), repo, "chain",
                                {t["tool_id"] for t in registry.descriptors()}, set())
    assert next(m["content"] for m in internal if m.get("name") == name) == content
    def wire():
        return next(m["content"] for m in ask("Review the receipt.")["messages"] if m.get("name") == name)
    summary = json.loads(wire())
    assert summary["models"][0]["artifact_id"] == "registered-fit-42"
    save_policy(tmp_path, EgressPolicy(providers={"remote": frozenset({"workbench_state"})}))
    assert request_details(repo, registry, references=[summary["result_ref"]]).ok
    restricted = wire()
    assert "private-estimate" not in restricted and "model_result" in restricted
    save_policy(tmp_path, EgressPolicy(providers={"remote": frozenset()}))
    restricted = wire()
    assert "registered-fit-42" not in restricted and "workbench_state" in restricted


def test_expanded_model_estimates_use_structured_column_redaction(tmp_path, monkeypatch):
    repo, registry, ask = setup(tmp_path, monkeypatch)
    facts = recorded_fit()
    facts["model_estimates"]["models"][0]["by_group"] = {"column": "private_group", "value": "forbidden-level"}
    name = "workbench_operation_result"
    content = outcome_text(facts)
    assert "forbidden-level" in content
    repo.append("chain", "custom_message", {"message_type": "agent_operation_result", "audience": "model",
                                           "name": name, "content": content, "metadata": facts})
    messages = ask("Read the fit.")["messages"]
    ref = json.loads(next(m["content"] for m in messages if m.get("name") == name))["result_ref"]
    save_policy(tmp_path, EgressPolicy(columns={"private_group": "restricted"}))
    assert request_details(repo, registry, references=[ref]).ok
    visible = next(m["content"] for m in ask("Expand the receipt.")["messages"] if m.get("name") == name)
    assert "forbidden-level" not in visible
    assert "private-estimate" in visible


@pytest.mark.parametrize("change", [None, "other_command", "pending", "executed", "denied", "other_question",
                                    "intervening_proposal", "different_candidate", "user_imitation", "generic"])
def test_focused_fit_recovery_journal(tmp_path, change):
    repo = JsonlSessionRepository(tmp_path / "workbench")
    repo.create_session("s", role="chain", chain_id="c")
    question = "Fit the selected design"
    repo.append("s", "design_advice_delivered", {"request_id": "sent", "fit_ref": "a" * 64})
    if change == "intervening_proposal":
        repo.append("s", "custom_message", {"message_type": "operation_proposal"})
    check = {
        "status": "partial", "scope": "question", "recovery_action": "inspect_and_repair",
        "recovery_scope": "question" if change == "generic" else "focused_evidence",
        "recovery_question_sha256": sha256_canonical(question if change != "other_question" else "Other"),
        "missing": [{"pending": "question:fit_completed_operation", "executed": "question:fit_registered_result",
                     "denied": "permission_denied"}.get(change, "question:fit_source_and_design")],
    }
    candidate = repo.append("s", "message", {"role": "assistant", "content": "A provisional response.",
        "stop_reason": "stop", "completion_check": check, "command_id": "cmd"})
    candidate_id = "other" if change == "different_candidate" else candidate.entry_id
    command = "changed" if change == "other_command" else "cmd"
    payload = {"message_type": "completion_recovery", "command_id": command, "candidate_entry_id": candidate_id,
               "audience": "model", "model_role": "user", "name": "workbench_completion_recovery"}
    if change == "user_imitation":
        repo.append("s", "message", {"role": "user", "content": "workbench_completion_recovery"})
    else:
        repo.append_once("s", "custom_message", payload, key=command, stage="completion_recovery:" + candidate_id)
    assert focused_fit_recovery(repo, "s", "cmd", question) is (change is None)
