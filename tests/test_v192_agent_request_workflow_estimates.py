"""Only verified fits and permitted grouped summaries reach the next provider request."""
import json

import pytest

from tests.test_v192_agent_request_projection import tool_content, request_details, setup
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
    msg = tool_content(ask(question, answered=False), "contract")
    fields = json.loads(msg)["output"]["proposal_fields"]
    assert fields["inspected_address"]["target"] == {"run_id": "owner", "node_ref": node}
    assert "iv_workflow_fields" not in fields


def receipt(repo, *, count=7, record="op", group="district", group_count=2, facts_out=None):
    source = {"artifact_id": "cleaned_dataset", "sha256": "f" * 64}
    scope = {"operation_record_id": "op", "owner_run_id": "run", "active_head_run_id": "run",
             "op_node_id": "stage:cleaned"}
    aid = "statistical_exploration_example"
    ref = {"artifact_type": "statistical_exploration", "artifact_id": aid,
           "operation_record_id": record, "sha256": "1" * 64}
    groups = [{"value": f"district-{i}", "filtered_row_count": count,
               "missing_policy": "variablewise", "sales": {"obs": count, "mean": 1234.56789}}
              for i in range(group_count)]
    result = {"schema_version": "statistical-exploration.v1", "operation": "summarize", "group_by": group,
              "dataset_source": source, "empty_group_values": [], "groups": groups,
              "filters": [{"column": "period", "operator": "eq", "value": "autumn"}]}
    step = {"step_id": "summary", "operation_id": "statistical.explore", "status": "completed",
            "read_with": scope, "artifacts": [{"artifact_type": ref["artifact_type"], "artifact_id": aid,
            "evidence_ref": ref, "result": result}], "artifacts_without_result_view": ["spare-artifact"] * 90}
    facts = {"operation_id": "operation.multi_step", "status": "completed", "proposal_id": "p", "results": [step]}
    if facts_out is not None:
        facts_out.append(json.loads(json.dumps(facts)))
    content = outcome_text(facts)
    groups[0]["sales"]["mean"] = 3456789
    repo.append("chain", "custom_message", {"audience": "model", "name": "workbench_operation_result",
                "message_type": "agent_operation_result", "content": content, "metadata": facts})


def test_registered_summary_on_wire(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    receipt(repo)
    text = wire(ask)
    summary, = json.loads(text)["workflow_summaries"]
    assert summary["filters"] == [{"column": "period", "operator": "eq", "value": "autumn"}]
    assert summary["group_by"] == "district"
    assert summary["groups"][0] == {"value": "district-0", "sales": {"obs": 7, "mean": 1234.56789}}
    assert summary["evidence_ref"]["operation_record_id"] == "op" and "read_with" not in summary
    assert "spare-artifact" not in text and "3456789" not in text


@pytest.mark.parametrize("change", ["aggregate", "metadata", "schema", "district", "period", "sales", "singleton"])
def test_restricted_cells_stay_off_wire_even_on_detail(tmp_path, monkeypatch, change):
    repo, registry, ask = setup(tmp_path, monkeypatch)
    receipt(repo, count=1 if change == "singleton" else 7)
    save_policy(tmp_path, EgressPolicy(providers={"remote": frozenset({"workbench_state", "model_result",
                "schema", "metadata", "aggregate", "rows"})}))
    admitted = json.loads(wire(ask))
    ref = admitted["result_ref"]
    assert admitted["workflow_summaries"][0]["groups"][0]["sales"]["obs"] == (1 if change == "singleton" else 7)
    if change in {"aggregate", "metadata", "schema"}:
        allowed = {"workbench_state", "model_result", "schema", "metadata", "aggregate"} - {change}
        policy = EgressPolicy(providers={"remote": frozenset(allowed)})
    elif change == "singleton":
        policy = EgressPolicy()
    else:
        policy = EgressPolicy(columns={change: "restricted"})
    save_policy(tmp_path, policy)
    for _ in range(2):
        content = wire(ask)
        for secret in ("district-0", "1234.56789", "3456789", "autumn"):
            assert secret not in content
        assert request_details(repo, registry, references=[ref]).ok


@pytest.mark.parametrize("change", [{"record": "wrong"}, {"group_count": 17}])
def test_large_or_unbound_groups_stay_on_demand(tmp_path, monkeypatch, change):
    repo, _, ask = setup(tmp_path, monkeypatch)
    receipt(repo, **change)
    assert "workflow_summaries" not in json.loads(wire(ask))


@pytest.mark.parametrize("change,kept", [({}, "result"), ({"group_count": 60}, "id"), ({"record": "wrong"}, None)])
def test_a_shortened_workflow_keeps_each_bound_result_id_and_its_small_result(tmp_path, monkeypatch, change, kept):
    repo, _, ask = setup(tmp_path, monkeypatch)
    receipt(repo, **change)
    summary = json.loads(wire(ask))
    if kept is None:
        assert "workflow_artifacts" not in summary
        return
    entry, = summary["workflow_artifacts"]
    assert entry["artifact_id"] == "statistical_exploration_example" and entry["operation_record_id"] == "op"
    assert entry["step_id"] == "summary" and entry["artifact_type"] == "statistical_exploration"
    assert ("result" in entry) is (kept == "result")
    if kept == "result":
        assert entry["result"]["groups"][0]["sales"] == {"obs": 7, "mean": 1234.56789}
        assert "3456789" not in json.dumps(summary)


@pytest.mark.parametrize("change", ["duplicate", "obs", "filter", "unavailable"])
def test_legacy_estimates_cannot_change_disclosure_or_source(tmp_path, monkeypatch, change):
    from workbench.agent.operation_outcome import recorded_outcome

    repo, registry, ask = setup(tmp_path, monkeypatch)
    facts = []
    receipt(_Appender(), facts_out=facts)
    item = facts[0]["results"][0]["artifacts"][0]
    cell = item["result"]["groups"][0]["sales"]
    if change == "filter":
        item["result"]["filters"][0]["value"] = 15872
    if change == "unavailable":
        item["available"] = False
    stored = outcome_text(facts[0])
    if change == "duplicate":
        stored = stored.replace('"mean": ', '"mean": "DUPLICATE_TEXT", "mean": ')
    if change == "obs":
        cell["obs"] = 1
    if change == "filter":
        item["result"]["filters"][0]["value"] = 5
    payload = {"message_type": "agent_operation_result", "name": "workbench_operation_result", "audience": "model",
               "content": stored, "metadata": facts[0]}
    assert recorded_outcome(payload) == outcome_text(facts[0]), "Use the verified scope for legacy fit numbers"
    repo.append("chain", "custom_message", payload)
    for mode in ("preview", "detail"):
        text = wire(ask)
        assert "DUPLICATE_TEXT" not in text and "15872" not in text
        assert ("1234.56789" in text) == (change in ("duplicate", "filter")), "Recheck disclosures after recall"
        if mode == "preview" and change != "obs":
            assert request_details(repo, registry, references=[json.loads(text)["result_ref"]]).ok


def test_conflicting_record_identity_never_reaches_a_workflow_receipt():
    from workbench.agent.request_projection import summarize_guarded

    facts = []
    receipt(_Appender(), facts_out=facts, record="other")
    step = facts[0]["results"][0]
    step.update(operation_record_id="other", estimate=109.782156)
    response = {"ok": True, "output": {"executed": True, **facts[0]}}
    message = {"role": "tool", "content": json.dumps(response)}
    view = json.loads(summarize_guarded(message, "r", tool_id="run_operation")["content"])["output"]
    assert "109.782156" not in json.dumps(view), "Never echo unbound results through the generic preview"
    assert not {"workflow_summaries", "workflow_artifacts"}.intersection(view), "Require matching step and read scope"
    step["artifacts"][0]["evidence_ref"]["operation_record_id"] = "op"
    assert "1234.56789" not in outcome_text(facts[0]), "Do not overwrite a conflicting step id with its scope"
    from workbench.agent.operation_outcome import recorded_outcome

    stored = outcome_text({**facts[0], "results": [dict(step, operation_record_id="op")]})
    assert "1234.56789" not in recorded_outcome({"metadata": facts[0], "content": stored})


@pytest.mark.parametrize("change", ["read_with", "owner", "artifact", "record", "nested", "no_scope", "unavailable"])
def test_conflicting_workflow_is_withheld_on_first_read_preview_and_recall(tmp_path, monkeypatch, change):
    from tests.test_v192_agent_request_projection import append_result
    from workbench.agent.request_details import result_reference

    repo, registry, ask = setup(tmp_path, monkeypatch)
    facts = []
    receipt(_Appender(), facts_out=facts, record="other" if change == "artifact" else "op")
    step = facts[0]["results"][0]
    if change == "unavailable":
        step["artifacts"][0]["available"] = False
    if change == "read_with":
        step["operation_record_id"] = "other"
    output = dict(facts[0], executed=True, operation_record_id="other" if change == "owner" else "op")
    if change in ("record", "nested"):
        output["operation"] = {"record_id": "other", "status": "completed"}
        if change == "nested":
            del output["operation_record_id"]
    if change == "no_scope":
        del step["read_with"]
        output["operation_record_id"] = "other"
    entry = append_result(repo, "chain", "run_operation", "result", output)
    ref = result_reference(str(repo.root.resolve()), "chain", entry.entry_id, "run_operation", entry.payload["content"])
    for mode in ("first", "preview", "recall"):
        if mode == "recall":
            assert request_details(repo, registry, references=[ref]).ok
        body = ask("Read the confirmed result.", answered=mode != "first")
        content = tool_content(body, "result")
        assert "1234.56789" not in content and "unverified" in content, "Reject conflicting identities before disclosure"
    assert "1234.56789" in entry.payload["content"]


def test_an_answered_run_operation_keeps_its_result_ids_within_the_budget(tmp_path):
    from workbench.agent.request_projection import RESULT_BYTES, WORKFLOW_ARTIFACTS, summarize_guarded

    facts = []
    receipt(_Appender(), facts_out=facts, group_count=30)
    step = facts[0]["results"][0]
    steps = [{**step, "step_id": f"s{i}", "artifacts": [{**step["artifacts"][0], "artifact_id": f"a{i}",
              "evidence_ref": {**step["artifacts"][0]["evidence_ref"], "artifact_id": f"a{i}"}}]}
             for i in range(WORKFLOW_ARTIFACTS + 3)]
    payload = {"ok": True, "error": None, "output": {"executed": True, "status": "completed", "results": steps}}
    message = {"role": "tool", "content": json.dumps(payload)}
    entries = json.loads(summarize_guarded(message, "r", tool_id="run_operation")["content"])["output"]["workflow_artifacts"]
    assert [entry["artifact_id"] for entry in entries] == [f"a{i}" for i in range(WORKFLOW_ARTIFACTS)]
    kept = [entry["result"] for entry in entries if "result" in entry]
    assert kept and len(kept) < len(entries)
    assert sum(len(json.dumps(item, separators=(",", ":")).encode()) for item in kept) <= RESULT_BYTES


class _Appender:
    def append(self, *_args):
        return None
