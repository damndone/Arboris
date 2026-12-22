"""Read one QR tool failure and bind it to its original provider receipt without executing a proposal."""
from __future__ import annotations

import json
import subprocess

from agent_eval import public_qr as qr
from agent_eval.failure_cases import load_source, outcomes
from agent_eval.recovery import canonical, sha, tape_rows, valid_receipt
from agent_eval_v192_sentinel import response_calls


def schema_replay(tool, arguments):
    """Check the envelope of this historical full proposal; do not invoke any tool handler."""
    if tool != "run_operation" or "proposal_ref" in arguments or "operation_id" not in arguments:
        return {"status": "outside_full_run_operation_envelope"}
    from workbench.agent.operations import OperationRegistry, normalize_operation_target
    from workbench.agent.tools import validation_details
    from workbench.agent.toolsets import _legacy_run_schema, _run_schema

    registry = OperationRegistry()
    schema = _legacy_run_schema(_run_schema(registry.proposal_tool_schema()))
    normalized = normalize_operation_target(registry, arguments)
    errors = validation_details(schema, normalized)
    return {"status": "invalid_tool_arguments" if errors else "accepted_by_schema",
            "constraints": [{"path": e["path"], "constraint": e["constraint"],
                             **({"missing_fields": e["missing_fields"]} if "missing_fields" in e else {})}
                            for e in errors], "schema_sha256": sha(canonical(schema))}


def inspect_first(root, failure=None):
    journal = qr.QRJournal(root)
    state = journal.state
    if sha(canonical(state["scope"])) != state["scope_sha256"]:
        raise ValueError("QR scope digest mismatch")
    plan = state["scope"]["plan"]
    if plan["position"] != qr.NAME or plan["root"] != str(journal.root):
        raise ValueError("journal scope differs from position or round root")
    terminal = state["positions"][qr.NAME]["terminal"]
    if terminal:
        source = {"kind": "final_record", "sha256": terminal["record_sha256"]}
    else:
        packets = [p for p in state["failures"].values() if p.get("state", {}).get("expected")
                   and (not failure or p["id"] == failure)]
        if not packets:
            raise ValueError("no registered tool failure or sealed product record")
        source = min(packets, key=lambda p: p["state"]["index"])["state"]["source"]
    directory = journal.directory(qr.NAME)
    record, project = load_source(journal, {"state": {"source": source, "position": qr.NAME}})
    if project != directory / "project" or terminal and sha(record["prompt"].encode()) != plan["prompt_sha256"]:
        raise ValueError("tool transcript project or original prompt identity mismatch")
    events = outcomes(record)
    first = next(((i, e) for i, e in enumerate(events) if not e["ok"] and
                  (not failure or "tool_" + e["class"] == failure)), None)
    if first is None:
        return {"position": qr.NAME, "first_divergence": None, "source": source}
    index, event = first
    entries = record["conversation"]["entries"]
    tool_result = entries[event["entry"]]["payload"]
    call_id = tool_result["tool_call_id"]
    call, = [c for c in entries[event["input_entry"]]["payload"]["tool_calls"] if c["tool_call_id"] == call_id]
    attempts = state["positions"][qr.NAME]["attempts"]
    receipts = [(n, row) for n, row in enumerate(tape_rows(directory), 1)
                if (call_id, call["tool_id"]) in response_calls(row["response_raw"])]
    if len(receipts) != 1:
        raise ValueError("tool call does not identify exactly one original provider response")
    ordinal, row = receipts[0]
    attempt, = [a for a in attempts if a["key"] == row["budget_reservation"]]
    proof = valid_receipt(row, attempt)
    if attempt.get("receipt") != proof or attempt["phase"] != "settled":
        raise ValueError("tool failure is not bound to a matching settled receipt")
    replay = schema_replay(call["tool_id"], call["arguments"])
    if "constraints" in replay:
        recorded = json.loads(tool_result["content"]).get("error_details", [])
        replay["same_recorded_constraints"] = replay["constraints"] == [
            {key: err[key] for key in ("path", "constraint", "missing_fields") if key in err} for err in recorded]
    return {"position": qr.NAME, "source_candidate": plan["git_head"],
            "replay_checkout": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=qr.ROOT, text=True).strip(),
            "scope_sha256": state["scope_sha256"], "dataset_sha256": plan["input_sha256"],
            "prompt_sha256": plan["prompt_sha256"], "source": source, "project": str(project),
            "record_path": str(directory / "record.json") if terminal else None,
            "first_divergence": {"provider_request": ordinal, "tool_result": index + 1, **event,
                                 "tool_call_id": call_id, "command_id": tool_result.get("command_id"),
                                 "request_sha256": attempt["body_sha256"], "response_sha256": proof["response_sha256"],
                                 "provider_tape_directory": str(directory), "reservation": attempt["key"]},
            "schema_replay": replay, "tool_executed": False, "real_requests": 0}
