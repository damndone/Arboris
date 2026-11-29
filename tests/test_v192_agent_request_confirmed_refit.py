"""A confirmed fit's derivation is usable from the next Ask request."""
import json

import pytest

from tests.test_v192_agent_request_projection import setup
from workbench.agent.operation_outcome import outcome_text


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
