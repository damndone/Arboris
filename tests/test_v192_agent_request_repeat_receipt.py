"""A large successful read keeps its turn-level repeat notice on the outgoing request."""
import json

from tests.test_v192_agent_request_projection import setup


def test_compact_read_preserves_the_repeat_notice_on_the_provider_wire(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    name = "inspect_operation_contract"
    guidance = "This inspection was already answered. Use its existing evidence."
    output = {"operation": {"operation_id": "model.rerun"}, "contract": {"notes": "a" * 3000}}
    for call_id in ("first", "repeat"):
        repo.append("chain", "message", {"role": "assistant", "content": "", "tool_calls": [
            {"tool_id": name, "tool_call_id": call_id, "arguments": {"operation_id": "model.rerun"}}]})
        receipt = {"ok": True, "error": None, "output": output}
        if call_id == "repeat":
            receipt.update(already_answered_this_turn=True, guidance=guidance)
        repo.append("chain", "message", {"role": "tool", "tool_call_id": call_id, "name": name,
                                         "content": json.dumps(receipt)})

    messages = ask("Summarize the evidence already found.")["messages"]
    sent = {m["tool_call_id"]: json.loads(m["content"]) for m in messages if m.get("role") == "tool"}
    assert "already_answered_this_turn" not in sent["first"]
    assert sent["repeat"]["already_answered_this_turn"] is True
    assert sent["repeat"]["guidance"] == guidance
    assert sent["repeat"]["result_ref"]
    assert "notes" not in sent["repeat"]["output"].get("contract", {})
