"""Public QR Ask uses a registered source and the same durable dispatch boundary as dev pilots.

Stop before nudging a focused answer whose evidence remains unavailable."""
import json
from pathlib import Path
import pytest
from agent_eval import public_qr
from agent_eval.budget import BudgetStop
from agent_eval.recovery import RecoveryJournal
from agent_eval.public_qr_turns import terminal_reason


def test_position_and_unknown_dispatch_are_bound(tmp_path):
    journal = public_qr.QRJournal.create(tmp_path/'round', {}, source_kind='independent_mock')
    assert list(journal.position_limits.items()) == [('qrdata.368.r1', 8)]
    with pytest.raises(ValueError):
        journal.directory('qrdata.397.r1')
    key = journal.admit(public_qr.NAME, b'{}', 8192)
    journal.send(public_qr.NAME, key)
    reopened = public_qr.QRJournal(journal.root)
    assert not reopened.reconcile()
    assert reopened.state['blocked'] == 'sent_without_receipt'
    with pytest.raises(BudgetStop):
        reopened.admit(public_qr.NAME, b'{}', 8192)
    with pytest.raises(ValueError):
        RecoveryJournal(journal.root)


def test_requires_position_specific_approval(tmp_path):
    plan = {'candidate': 'a'*40, 'position': public_qr.NAME, 'root': str(tmp_path)}
    wrong = tmp_path/'approval.json'
    wrong.write_text(json.dumps({'decision': 'approve', 'position': 'wage.iv.pair'}))
    with pytest.raises(ValueError, match='authorization'):
        public_qr.approval(plan, wrong, 'test-token')


@pytest.mark.parametrize(("status", "payload", "expect"), [
    ("idle", {"early_probability_question": {"needs": "units"}}, "needs_user_input"),
    ("idle", {"completion_check": {"probability_change_clarification": {"missing": "coding"}}}, "needs_user_input"),
    ("awaiting_user_input", {}, "needs_user_input"),
    ("blocked", {}, "needs_user_input"),
    ("transport_error", {}, "transport_error"),
    ("idle", {"completion_check": {"status": "partial", "missing": ["source"]}}, "incomplete_delivery"),
    ("idle", {"completion_check": {"status": "requirements_met", "missing": []}}, "completion_marker"),
])
def test_terminal_receipt_precedes_nudge_and_eligibility(status, payload, expect):
    from agent_eval.public_qr_turns import terminal_reason
    assert terminal_reason(
        {"status": status, "reply": "ANALYSIS COMPLETE\nFINAL ANSWER: 9.2"}, payload, []) == expect


def test_exhausted_public_qr_does_not_wait_but_receipt_replay_remains_local(tmp_path, monkeypatch):
    import asyncio
    import time
    from agent_eval.budget import TaskStop

    journal = public_qr.QRJournal.create(tmp_path / "round", {}, source_kind="independent_mock")
    with journal._change() as state:
        state["last_send"] = time.time()
        state["positions"][public_qr.NAME]["attempts"] = [{"phase": "settled"}] * 8

    async def unexpected_sleep(_delay):
        pytest.fail("exhausted position waited before refusing a new call")
    monkeypatch.setattr(asyncio, "sleep", unexpected_sleep)
    guard = object.__new__(public_qr.QRGuard)
    guard.journal, guard.name, guard.remaining = journal, public_qr.NAME, 0
    with pytest.raises(TaskStop):
        asyncio.run(guard.wait_for_request_slot())
    guard.remaining = 1
    asyncio.run(guard.wait_for_request_slot())
    with pytest.raises(TaskStop):
        journal.admit(public_qr.NAME, b"{}", 8192)
    assert len(journal.state["positions"][public_qr.NAME]["attempts"]) == 8


def test_qr_monitor_registers_failure_once_and_restores_original_input(tmp_path):
    from agent_eval.failure_cases import ToolMonitor, capture_tools, load_source
    from agent_eval.recovery import canonical, sha
    scope = {"plan": {"policy": {"source": "test"}}}
    journal = public_qr.QRJournal.create(tmp_path / "test-round", scope, source_kind="independent_mock")
    directory = journal.directory(public_qr.NAME)
    project = directory / "project"
    sessions = project / "workbench" / "agent-sessions"
    sessions.mkdir(parents=True)
    call = {"tool_call_id": "observed", "tool_id": "run_operation", "arguments": {"preconditions": {}}}
    entries = [{"entry_type": "message", "payload": {"role": "assistant", "tool_calls": [call]}},
               {"entry_type": "message", "payload": {"role": "tool", "name": "run_operation",
                 "tool_call_id": "observed", "content": '{"ok":false,"error":"invalid_tool_arguments"}'}}]
    (sessions / "agent_chain_test.jsonl").write_text("".join(json.dumps(e) + "\n" for e in entries))
    record = {"project_root": str(project), "conversation": {"entries": entries}}
    (directory / "record.json").write_text(json.dumps(record))
    ToolMonitor(journal, public_qr.NAME, directory).poll()
    capture_tools(journal, public_qr.NAME, record)
    packet, = journal.state["failures"].values()
    restored, source_project = load_source(journal, packet)
    assert packet["state"]["expected"]["input_sha256"] == sha(canonical(call["arguments"]))
    assert packet["state"]["policy_binding"] == sha(canonical(scope["plan"]["policy"]))
    assert "inspect-qr-failure --public-qr" in packet["replay_command"]
    assert source_project == project and restored["conversation"]["entries"] == entries


@pytest.mark.parametrize(("command", "handler"), [
    ("start", "schedule"), ("resume", "schedule"), ("_own", "supervise"), ("_worker", "worker"),
])
def test_public_qr_host_selects_the_pinned_registered_model(tmp_path, monkeypatch, command, handler):
    import sys
    import agent_eval_v192_recover as host
    from agent_eval.budget import NVIDIA_BASE_URL, NVIDIA_MODEL, NVIDIA_PROVIDER_ID, PinnedNvidiaEvaluationGuard
    from workbench.llm.config import load_llm_config

    other = "deepseek-ai/deepseek-v4.1-flash"
    config = tmp_path / "providers.json"
    config.write_text(json.dumps({"active_provider_id": NVIDIA_PROVIDER_ID, "providers": [{
        "id": NVIDIA_PROVIDER_ID, "name": "test", "base_url": NVIDIA_BASE_URL, "api_key": "mock-credential",
        "model": other, "models": [{"request_model": model, "display_name": model,
                                   "reasoning_efforts": ["high"], "reasoning_effort": "high"}
                                  for model in [other, NVIDIA_MODEL]],
    }]}))
    original = config.read_bytes()
    monkeypatch.setenv("WORKBENCH_LLM_CONFIG_PATH", str(config))
    monkeypatch.setenv("WORKBENCH_AGENT_MODEL", other)
    assert load_llm_config().model == other
    monkeypatch.setattr(host, "PUBLIC_QR", True)
    monkeypatch.setattr(sys, "argv", ["recover", command, "--public-qr", "--out", str(tmp_path)])

    def verify(*args, **kwargs):
        selected = load_llm_config()
        PinnedNvidiaEvaluationGuard.verify_config(selected)
        assert selected.api_key == "mock-credential"
        return 0

    monkeypatch.setattr(host, handler, verify)
    registered = []
    monkeypatch.setattr(host.pilot, "register_live_round", lambda *args, **kwargs: registered.append(kwargs))
    assert host.main() == 0
    assert [entry["tasks"] for entry in registered] == ([["qrdata.368"]] if command == "start" else [])
    assert config.read_bytes() == original
    assert host.launch_agent(tmp_path, "candidate", "start", public_qr=True)["EnvironmentVariables"] == {
        "WORKBENCH_AGENT_MODEL": NVIDIA_MODEL}
    assert "EnvironmentVariables" not in host.launch_agent(tmp_path, "candidate", "start")


@pytest.mark.parametrize(("status", "pending", "expected"), [
    ("idle", [], "incomplete_delivery"),
    ("idle", [{"proposal_id": "fit"}], None),
    ("awaiting_approval", [{"proposal_id": "fit"}], None),
    ("awaiting_user_input", [], "needs_user_input"),
])
def test_focused_partial_without_final_answer(status, pending, expected):
    check = {"recovery_scope": "focused_evidence", "status": "partial", "missing": ["fit_receipt"]}
    turn = {"status": status, "reply": "The fit is missing its confirmation receipt."}

    assert terminal_reason(turn, {"completion_check": check}, pending) == expected


@pytest.mark.parametrize("override", [
    {"recovery_scope": "analysis"}, {"status": "requirements_met"}, {"missing": []},
])
def test_other_idle_checks_preserve_existing_continuation(override):
    check = {"recovery_scope": "focused_evidence", "status": "partial", "missing": ["fit_receipt"], **override}

    assert terminal_reason({"status": "idle", "reply": "Inspecting results."}, {"completion_check": check}, []) is None
