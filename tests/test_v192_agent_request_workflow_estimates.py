"""Small registered workflow fits are actionable in the next provider request."""
import json

import pytest

from tests.test_v192_agent_request_projection import request_details, setup
from workbench.agent.operation_outcome import outcome_text
from workbench.agent.context import ContextBuilder
from workbench.agent.request_details import request_messages
from workbench.agent.session import EntryRef
from workbench.egress import EgressPolicy, save_policy


def workflow_receipt(repo, *, count=2, registered=True):
    ref = {"run_id": "fit", "model_id": "ols", "artifact_id": "ols", "binding_status": "registered",
           "completion_ref": {"run_id": "fit" if registered else "other", "artifact_id": "ols"}}
    model = {"run_id": "fit", "model_id": "ols", "r_squared": 0.851,
             "by_group": {"column": "private_group", "value": "private-level"},
             "coefficients": [{"term": f"x{i}", "estimate": 0.23} for i in range(count)], "evidence_ref": ref}
    facts = {"status": "completed", "proposal_id": "p", "operation_id": "operation.multi_step",
             "results": [{"status": "completed", "operation_id": "model.genesis", "step_id": "fit",
                          "model_branches": [{"branch_id": "primary", "run_id": "fit", "model_id": "ols"}],
                          "model_estimates": {"models": [model], "runs_not_shown": []},
                          "artifacts_without_result_view": ["long-artifact-name"] * 65}]}
    content = outcome_text(facts)
    model["r_squared"] = 123456
    return repo.append("chain", "custom_message", {"audience": "model", "message_type": "agent_operation_result",
                       "name": "workbench_operation_result", "content": content, "metadata": facts})


def wire(ask):
    return next(m["content"] for m in ask("Report the confirmed fit.")["messages"]
                if m.get("name") == "workbench_operation_result")


def test_small_registered_workflow_estimates_are_on_wire(tmp_path, monkeypatch):
    repo, registry, ask = setup(tmp_path, monkeypatch)
    workflow_receipt(repo)
    text = wire(ask)
    preview = json.loads(text)
    model, = preview["workflow_fits"][0]["model_estimates"]["models"]
    assert model["r_squared"] == 0.851 and model["coefficients"][1]["estimate"] == 0.23
    assert "long-artifact-name" not in text and "123456" not in text
    save_policy(tmp_path, EgressPolicy(providers={"remote": frozenset({"workbench_state"})}))
    assert "0.851" not in wire(ask)
    assert request_details(repo, registry, references=[preview["result_ref"]]).ok
    assert "0.851" not in wire(ask)
    save_policy(tmp_path, EgressPolicy(columns={"private_group": "restricted"}))
    assert request_details(repo, registry, references=[preview["result_ref"]]).ok
    assert "private-level" not in wire(ask)


@pytest.mark.parametrize("count,registered", [(120, True), (2, False)])
def test_large_or_unbound_workflow_fit_stays_on_demand(tmp_path, monkeypatch, count, registered):
    repo, _, ask = setup(tmp_path, monkeypatch)
    workflow_receipt(repo, count=count, registered=registered)
    result = json.loads(wire(ask))
    assert "result_ref" in result and "workflow_fits" not in result


def test_inherited_workflow_stays_behind_its_branch_reference(tmp_path, monkeypatch):
    from workbench.agent.request_projection import summarize_guarded
    from workbench.egress import REQUEST_RESULT_REF

    repo, _, _ = setup(tmp_path, monkeypatch)
    entry = workflow_receipt(repo)
    answered = repo.append("chain", "message", {"role": "assistant", "content": "Read."})
    repo.create_session("fork", chain_id="fork", role="chain", inherited_parent_ref=EntryRef("chain", answered.entry_id))
    snapshot = ContextBuilder(repo).build("fork")
    messages = request_messages(snapshot, repo, "fork", set(), set())
    receipt = next(m for m in messages if m.get("name") == "workbench_operation_result")
    guarded = summarize_guarded(receipt, receipt[REQUEST_RESULT_REF], workflow_steps=entry.payload["metadata"]["results"])
    assert "workflow_fits" not in json.loads(guarded["content"])


@pytest.mark.parametrize("question", ["Fit OLS with an interaction.", "Use GMM."])
def test_other_fits_keep_the_inspected_address_without_iv_guidance(tmp_path, monkeypatch, question):
    from tests.test_v192_agent_request_projection import append_result
    from workbench.agent.workflow_contracts import workflow_step_vocabulary

    repo, _, ask = setup(tmp_path, monkeypatch)
    node = "stage:cleaned"
    output = {"active_head_run_id": "head", "context_version": "v1", "context_fingerprint": "fingerprint",
              "owner_resolution": "active_head_contains_node", "owner_run_id": "owner", "op_node_id": node,
              "node": {"kind": "dataset_stage", "id": node},
              "operation": {"operation_id": "operation.multi_step", "operation_version": "v1"},
              "contract": {"step_vocabulary": workflow_step_vocabulary()}}
    append_result(repo, "chain", "inspect_operation_contract", "contract", output)
    msg = next(m["content"] for m in ask(question, answered=False)["messages"] if m.get("tool_call_id") == "contract")
    fields = json.loads(msg)["output"]["proposal_fields"]
    assert fields["inspected_address"]["target"] == {"run_id": "owner", "node_ref": node}
    assert "iv_workflow_fields" not in fields
