"""Original provider-neutral fit receipts, final HTTP projection and egress."""
import json

from tests.test_v192_agent_request_confirmed_refit import recorded_fit
from tests.test_v192_agent_request_projection import request_details, setup
from workbench.agent.context import ContextBuilder
from workbench.agent.operation_outcome import outcome_text
from workbench.agent.request_details import request_messages
from workbench.egress import EgressPolicy, save_policy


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
