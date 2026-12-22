"""Verified independent means keep their direction, source, scope and sharing restrictions."""
import json

from tests.test_agent_plan_preflight import _execute_tool
from tests.test_research_egress import _guard
from tests.test_research_intents import confirm, data, design_fixture
from workbench.egress import EgressPolicy, egress_project, guard_outgoing_messages, save_policy
from workbench.research_intents import summary


def test_numeric_group_signed_results_reject_mismatched_artifacts(tmp_path, monkeypatch):
    frame = data(10)
    frame["city"] = (frame["city"] == "A").astype(int)
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.read_only_runner = None
    intent = {"design": "compare_means", "group": "city", "outcome": "deposits"}
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"}, "intent": intent}
    record = confirm(case, _execute_tool(case, "run_operation", args))
    assert record.status == "completed", record.error
    receipt = case.orchestrator.context_provider.executed_workflow_results(record)[-1]["research"]
    assert receipt["minimum_cell_size"] == 20 and receipt["includes_model"] is False
    rows = receipt["results"]
    assert [r["value"] for r in rows[:3]] == [17.5, 19., 1.5] and rows[3]["value"] < 0
    assert all(r["refs"] == rows[0]["refs"] for r in rows)
    assert "17.5" in _guard(case.project_root, receipt, EgressPolicy(), "confirmation")
    restricted = EgressPolicy(columns={"city": "restricted"})
    assert "17.5" not in _guard(case.project_root, receipt, restricted, "tool")
    record.outputs["workflow_state"]["steps"]["comparison"]["artifact_ids"] = ["missing"]
    assert "results" not in summary(case.project_root, record.preconditions["research"], record)


def test_constant_groups_keep_means_and_do_not_invent_a_test(tmp_path, monkeypatch):
    frame = data(2)
    frame["deposits"] = frame["city"].map({"A": 5., "B": 8.})
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.read_only_runner = None
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"},
            "intent": {"design": "compare_means", "group": "city", "outcome": "deposits"}}
    record = confirm(case, _execute_tool(case, "run_operation", args))
    assert record.status == "completed", record.error
    rows = summary(case.project_root, record.preconditions["research"], record)["results"]
    assert [r["value"] for r in rows] == [5., 8., 3., "Unavailable", "T_TEST_ZERO_VARIANCE"]


def test_real_read_only_receipt_rechecks_both_views_on_each_send(tmp_path, monkeypatch):
    from workbench.http.agent_operation_routes import _run_read_only_proposal

    case = design_fixture(tmp_path, monkeypatch, data(10))
    root, orch = case.project_root, case.orchestrator
    orch.read_only_runner = lambda proposal, actor=None: _run_read_only_proposal(root, orch, proposal, actor)
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"},
            "intent": {"design": "compare_means", "group": "city", "outcome": "deposits"}}
    result = _execute_tool(case, "run_operation", args)
    assert result.ok and result.output["executed"], result
    local = result.output["results"][0]
    artifact = local["artifacts"][0]
    original = json.dumps({"ok": True, "output": result.output})
    messages = [{"role": "assistant", "tool_calls": [{"id": "result", "type": "function", "function": {
        "name": "run_operation", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "result", "content": original}]

    def send(policy):
        save_policy(root, policy)
        with egress_project(root):
            return guard_outgoing_messages(messages, base_url="https://remote.example/v1")[-1]["content"]

    allowed = send(EgressPolicy())
    step, = json.loads(allowed)["output"]["results"]
    assert step["research"] == local["research"]
    assert step["artifacts"][0]["evidence_ref"] == artifact["evidence_ref"]
    assert "inspect_operation_artifact" in step["artifacts"][0]["result"]["read_with"]
    assert allowed.count("17.5") == 1 and len(allowed) < len(original)
    for policy in (EgressPolicy(columns={"city": "restricted"}),
                   EgressPolicy(providers={"remote": frozenset({"workbench_state", "schema", "metadata"})})):
        denied = send(policy)
        assert "17.5" not in denied and "0.2957" not in denied
    assert messages[1]["content"] == original and artifact["result"]["results"]
    local["research"]["results"][0]["refs"] = ["another:product"]
    messages[1]["content"] = json.dumps({"ok": True, "output": result.output})
    assert json.loads(send(EgressPolicy()))["output"]["results"][0]["artifacts"] == [artifact]
