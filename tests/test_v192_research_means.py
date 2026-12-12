"""Verified independent means keep their direction, source, scope and sharing restrictions."""
from tests.test_agent_plan_preflight import _execute_tool
from tests.test_research_egress import _guard
from tests.test_research_intents import confirm, data, design_fixture
from workbench.egress import EgressPolicy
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
