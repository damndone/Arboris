"""The provider gets only registered, admissible grouped summary cells."""
import json

import pytest

from tests.test_v192_agent_request_projection import setup, request_details
from tests.test_v192_agent_request_workflow_estimates import wire
from workbench.agent.operation_outcome import outcome_text
from workbench.egress import EgressPolicy, save_policy


def receipt(repo, *, count=7, record="op", group="district", group_count=2):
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
    assert summary["evidence_ref"]["operation_record_id"] == summary["read_with"]["operation_record_id"] == "op"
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
