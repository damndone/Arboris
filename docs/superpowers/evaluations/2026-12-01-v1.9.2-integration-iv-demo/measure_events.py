"""Measure retained product events up to the first runnable card and the visible answer."""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path


def entries(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def elapsed(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def phase(rows, start, end, *, terminal_invocation=None):
    receipts = [r for r in rows if r["entry_type"] == "tool_receipt"
                and start <= r["created_at"] <= end]
    # A pending card is written just before the tool records its own receipt.
    if terminal_invocation and not any(r["payload"]["invocation_id"] == terminal_invocation for r in receipts):
        receipts.append(next(r for r in rows if r["entry_type"] == "tool_receipt"
                             and r["payload"]["invocation_id"] == terminal_invocation))
    return {"started": start, "ended": end, "elapsed_s": elapsed(start, end),
            "tools": len(receipts),
            "failures": sum(r["payload"]["tool_result"].get("ok") is False for r in receipts),
            "by_tool": dict(Counter(r["payload"]["tool_id"] for r in receipts))}


def measure(project, fit_session, comparison_session):
    root = project / "workbench"
    def messages(sid):
        return entries(root / "agent-sessions" / (sid + ".jsonl"))
    fit, comparison = messages(fit_session), messages(comparison_session)
    def start(rows):
        return next(r["created_at"] for r in rows if r["entry_type"] == "message" and r["payload"].get("role") == "user")
    cards = sorted((history for path in (root / "proposals").glob("*.jsonl")
                    if (history := entries(path)) and history[0].get("session_id") == fit_session
                    and history[0].get("operation_id") == "operation.multi_step"
                    and any(step.get("spec", {}).get("model_family") == "iv_2sls"
                            for step in history[0]["changes"]["steps"])),
                   key=lambda h: h[0]["created_at"])
    first = cards[0][0]
    accepted = next(r for r in fit if r["entry_type"] == "tool_receipt"
                    and first["proposal_id"] in json.dumps(r["payload"]["tool_result"].get("output")))
    reply = next(r for r in reversed(comparison) if r["entry_type"] == "message"
                 and r["payload"].get("role") == "assistant" and r["payload"].get("stop_reason") == "stop"
                 and r["payload"].get("content"))
    return {"project": project.name, "fit_session": fit_session, "comparison_session": comparison_session,
            "first_card": phase(fit, start(fit), first["created_at"], terminal_invocation=accepted["payload"]["invocation_id"]),
            "comparison_answer": phase(comparison, start(comparison), reply["created_at"]),
            "answer_entry": reply["entry_id"],
            "answer_sha256": hashlib.sha256(reply["payload"]["content"].encode()).hexdigest(),
            "cards": [{"id": h[0]["proposal_id"], "last_status": h[-1]["status"],
                       "target_and_spec_sha256": hashlib.sha256(json.dumps(
                           [h[0]["operation_id"], h[0]["target"], h[0]["changes"]], sort_keys=True).encode()).hexdigest()}
                      for h in cards]}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("fit_session")
    p.add_argument("comparison_session")
    args = p.parse_args()
    print(json.dumps(measure(args.project, args.fit_session, args.comparison_session), indent=2))
