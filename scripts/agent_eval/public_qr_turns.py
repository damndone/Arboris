"""Resume the scheduled QR Ask on its original project, session, command and recorded model step."""
from __future__ import annotations

import asyncio
from datetime import datetime
import os
import json
import time

from agent_eval import public_qr as qr
from agent_eval.budget import BudgetStop, TaskStop
from agent_eval.external import final_answer_lines
from agent_eval.runner import COMPLETION_MARKERS, NUDGE_EN, Policy, _active_head, _confirm, _pending_proposals, _session_entries, _turn
from workbench.artifacts import write_text_durable


def save(path, value):
    write_text_durable(path, json.dumps(value, ensure_ascii=False))


def load(path):
    return json.loads(path.read_bytes())


def turns(project, session):
    records = (load(path) for path in (project/"workbench/agent-turns").glob("turn_*.json"))
    return {r["turn_id"]: r for r in records if r["session_id"] == session}


def blocked(journal, reason):
    journal.block(reason, qr.NAME)
    raise BudgetStop(reason)


def next_turn(client, journal, guard, project, state):
    from workbench.cli_agent import resume_headless
    sid = state["session_id"]
    new = [v for k, v in turns(project, sid).items() if k not in state["before"]]
    admissions = journal.state["positions"][qr.NAME]["attempts"][state["start_attempt"]:]
    sent = [a for a in admissions if "sent_at" in a]
    prompt = state["next_prompt"]
    if not new:
        if sent:
            blocked(journal, "sent_without_product_command")
        return _turn(client, project, sid, prompt, "proposal_only", "ask", transport="headless")
    if len(new) != 1:
        blocked(journal, "ambiguous_product_command")
    turn = new[0]
    command = turn["command_id"]
    entries = [e for e in _session_entries(project, sid) if e["payload"].get("command_id") == command]
    if turn["status"] == "completed":
        assistant = next((e for e in reversed(entries)
                         if e["entry_type"] == "message" and e["payload"].get("role") == "assistant"), None)
        if not assistant:
            blocked(journal, "completed_command_without_assistant")
        body = {"assistant": assistant["payload"], "session_id": sid,
                "status": "awaiting_approval" if _pending_proposals(client, project, sid) else "idle"}
    else:
        checkpoints = [e for e in entries if e["entry_type"] == "turn_state"]
        stage = checkpoints[-1]["payload"].get("stage") if checkpoints else None
        stage_time = datetime.fromisoformat(checkpoints[-1]["created_at"]).timestamp() if checkpoints else 0
        if stage == "provider" and admissions and admissions[-1]["phase"] == "proved_unsent":
            guard.unsent_digest = admissions[-1]["body_sha256"]
        elif stage == "provider" and sent and stage_time <= sent[-1]["sent_at"]:
            key = sent[-1]["key"]
            if sent[-1]["phase"] != "settled":
                blocked(journal, "unsettled_provider_stage")
            guard.restore_receipt(key)
        elif sent and stage not in {"provider", "assistant", "repair", "ready", "terminal", "phase_applied", "phase_received"}:
            blocked(journal, "unidentified_provider_stage")
        body = asyncio.run(resume_headless(project, sid, turn["turn_id"], on_event=lambda e: None))
        if guard.remaining:
            blocked(journal, "unused_provider_receipt")
    return {"user": prompt if prompt is not None else "<workbench continuation>", "status": body["status"],
            "reply": (body.get("assistant") or {}).get("content") or "", "error": body.get("error"),
            "transport": "headless", "headless_result": body, "restored_turn_id": turn["turn_id"], "command_id": command}


def recover_confirmation(journal, client, project, session, card):
    from workbench.agent.operations import OperationRecordStore
    found = [r for r in OperationRecordStore(project/"workbench", create=False).list_records()
             if r.agent_session_id == session and r.proposal_id == card["proposal_id"]]
    if len(found) != 1 or found[0].proposal_revision != card["revision"] or found[0].proposal_fingerprint != card["fingerprint"]:
        blocked(journal, "confirmation_without_unique_matching_operation")
    op = found[0]
    route = f"/agent/sessions/{session}/operations/{op.record_id}"
    if op.status in {"running", "submitted"}:
        client.post(route+"/reconcile", params={"project_root": str(project)}).raise_for_status()
    response = client.get(route, params={"project_root": str(project)})
    response.raise_for_status()
    value = response.json()["operation"]
    if value["status"] in {"running", "submitted"}:
        raise InterruptedError("confirmed operation still running")
    return {"proposal_id": card["proposal_id"], "operation_id": card["operation_id"], "status": value["status"],
            "record_id": op.record_id, "restored_from_product": True}


def terminal_reason(turn, assistant, pending):
    status = turn.get("status")
    check = assistant.get("completion_check") or {}
    completion = assistant.get("analysis_completion") or {}
    if status in {"failed", "transport_error", "cancelled", "aborted"} or turn.get("error"):
        return "transport_error"
    if (status in {"blocked", "needs_input", "awaiting_user_input", "awaiting_plan_approval"}
            or assistant.get("early_probability_question") or check.get("probability_change_clarification")):
        return "needs_user_input"
    reply = turn.get("reply") or ""
    if any(marker in reply for marker in COMPLETION_MARKERS) or final_answer_lines(reply):
        if pending or check.get("status") != "requirements_met" or check.get("missing"):
            return "incomplete_delivery"
        if not final_answer_lines(reply):
            return "missing_final_answer"
        return "completion_marker" if any(marker in reply for marker in COMPLETION_MARKERS) else "final_answer"
    if completion.get("server_marker") and completion.get("status") == "completed":
        return "missing_final_answer"
    if (status == "idle" and not pending and check.get("recovery_scope") == "focused_evidence"
            and check.get("status") == "partial" and check.get("missing")):
        return "incomplete_delivery"
    return None


def run_position(journal, config, *, guard_type=qr.QRGuard):
    from agent_eval.recorder import provider_tape
    from agent_eval_run import TestClient, app, create_project, _seed
    from agent_eval_v192_replay_policy import check_replay_policy
    from agent_eval_v192_state import worker_state_dirs
    d = journal.directory(qr.NAME)
    if journal.completed(qr.NAME):
        return
    os.environ.update(worker_state_dirs(d))
    original = load(qr.SOURCE/"record.json")
    project = d/"project"
    checkpoint = d/"ask.json"
    from agent_eval.failure_cases import ToolMonitor, capture_tools
    guard = guard_type(journal, config)
    guard.tool_monitor = ToolMonitor(journal, qr.NAME, d)
    policy = Policy(mode="ask", language="en")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        if not checkpoint.exists():
            if project.exists() or journal.state["positions"][qr.NAME]["attempts"]:
                blocked(journal, "incomplete_initial_session")
            project = create_project(d, "project").root
            save(d/"policy.json", check_replay_policy(qr.SOURCE/"project", project))
            rid = _seed(project, qr.SOURCE/"billboard_impact.csv", original["seed_model"])
            req = {"role": "chain", "chain_id": "run:"+rid, "run_id": rid, "context_packet": {},
                   "focus": {"kind": "node", "id": "stage:cleaned", "run_id": rid, "label": "Imported data"}}
            res = client.post("/agent/sessions", params={"project_root": str(project)}, json=req)
            res.raise_for_status()
            state = {"seed": rid, "session_id": res.json()["session_id"], "started": time.time(), "turns": [],
                     "confirmations": [], "nudges": 0, "continuations": 0, "phase": "turn", "next_prompt": original["prompt"],
                     "before": [], "start_attempt": 0}
            save(checkpoint, state)
        s = load(checkpoint)
        sid = s["session_id"]
        check_replay_policy(qr.SOURCE/"project", project)
        with provider_tape(d/"provider_tape.jsonl", budget=guard) as tape:
            tape.context = {"task": qr.NAME, "session": sid}
            while s["phase"] != "done":
                if s["phase"] == "turn":
                    try:
                        reply = next_turn(client, journal, guard, project, s)
                    except TaskStop:
                        s.update(phase="done", stop="position_limit")
                    else:
                        s["turns"].append(reply)
                        s["phase"] = "proposals"
                elif s["phase"] == "confirm":
                    proposal = s["confirming"]
                    if s.get("confirm_started"):
                        outcome = recover_confirmation(journal, client, project, sid, proposal)
                    else:
                        s["confirm_started"] = True
                        save(checkpoint, s)
                        outcome = _confirm(client, project, sid, _active_head(
                            client, project, sid, s["seed"]), proposal)
                    s["confirmations"].append(outcome)
                    s.pop("confirm_started", None)
                    s["phase"] = "proposals"
                else:
                    turn = s["turns"][-1]
                    message_id = (turn.get("headless_result", {}).get("assistant") or {}).get("entry_id")
                    assistants = [e for e in _session_entries(project, sid) if e["entry_type"] == "message"
                                  and e["payload"].get("role") == "assistant"]
                    assistant = next((e["payload"] for e in reversed(assistants)
                                      if message_id is None or e["entry_id"] == message_id), {})
                    pending = _pending_proposals(client, project, sid)
                    reason = terminal_reason(turn, assistant, pending)
                    if reason:
                        s.update(phase="done", stop=reason)
                    elif time.time() - s["started"] > policy.max_wall_s:
                        s.update(phase="done", stop="wall_clock")
                    elif s["confirmations"] and s["confirmations"][-1]["status"] != "completed":
                        s.update(phase="done", stop="confirmation_failed")
                    elif pending:
                        s.update(phase="confirm", confirming=pending[0])
                    else:
                        confirmed = bool(s.pop("confirming", None))
                        if not confirmed and s["nudges"] >= policy.max_nudges:
                            s.update(phase="done", stop="nudge_budget")
                        else:
                            s["continuations"] += int(confirmed)
                            s["nudges"] += int(not confirmed)
                            s.update(phase="turn", next_prompt=None if confirmed else NUDGE_EN,
                                     before=list(turns(project, sid)), start_attempt=len(journal.state["positions"][qr.NAME]["attempts"]))
                save(checkpoint, s)
    if not journal.reconcile():
        raise BudgetStop(journal.state["blocked"])
    con = {k: s[k] for k in ("session_id", "turns", "confirmations", "nudges", "continuations")}
    con.update(transport="headless", requested_mode="ask", execution_mode_request="ask", execution_policy="proposal_only",
               plan_approvals=0, user_actions=len(s["confirmations"])+s["nudges"], completed_marker=s["stop"] in {"completion_marker", "final_answer"},
               stop_reason=s["stop"], wall_s=round(time.time()-s["started"], 1), entries=_session_entries(project, sid))
    record = {k: original[k] for k in ("task_id", "repeat", "language", "prompt", "transport", "suite", "source", "answer",
                                       "question_type", "reference", "setup", "seed_model")}
    delivered = s["stop"] in {"completion_marker", "final_answer"}
    status = "ran" if delivered else s["stop"]
    record.update(status=status, conversation=con, project_root=str(
        project), seed_run_id=s["seed"], elapsed_s=con["wall_s"])
    save(d/"record.json", record)
    capture_tools(journal, qr.NAME, record)
    score = qr.grade(d)
    save(d/"score.json", score)
    journal.terminal(qr.NAME, status, scored=delivered and type(score.get("correct")) is bool)
