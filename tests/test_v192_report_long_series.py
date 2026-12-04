"""A run whose evidence passes the fact limit still drafts a report (2026-12-04).

A Kaplan-Meier post-estimation in the dev survival task listed 28,796 curve points and 4,354 risk-set rows as
facts, so every report read failed with MANUAL_REPORT_EVIDENCE_LIMIT and the Agent could not report its result.
Past the limit, long series stay in their registered artifacts and the draft names them in its limitations.
"""
from tests.test_manual_reports import draft, report_case  # noqa: F401
from workbench.artifacts import register_artifact, write_json
from workbench.projects import create_run
from workbench.services import manual_reports


def _survival(case, points):
    _, project, run, _ = case
    source_run = create_run(project.root, mode="auto")
    path = source_run.root / "workflow_km.json"
    curve = [{"time": index, "survival": round(1 - index / (points + 1), 6)} for index in range(points)]
    write_json(path, {"source": {"run_id": source_run.run_id, "model_run_id": run.run_id, "workflow_id": "wf_km",
                                 "workflow_step_id": "km", "operation_id": "survival.kaplan_meier"},
                      "result": {"median_survival": 17.5, "curves": [{"group": "a", "points": curve}]}})
    register_artifact(source_run.root, "km", path, "statistical_test", "survival.kaplan_meier", [])


def test_a_draft_past_the_fact_limit_leaves_long_series_to_their_artifact(report_case):
    _survival(report_case, manual_reports.MAX_FACTS)
    snapshot = draft(report_case)
    km = [fact for fact in snapshot["facts"] if fact["source"]["artifact_ids"] == ["km"]]
    assert any(fact["value"] == 17.5 for fact in km)
    assert not any("/points/" in fact["field"] for fact in km)
    assert any(fact["value"] == 1.25 for fact in snapshot["facts"])
    note = snapshot["limitations"][-1]
    assert "post_estimation/curves/*/points" in note and str(manual_reports.MAX_FACTS) in note


def test_a_draft_within_the_limit_keeps_every_series_point(report_case):
    _survival(report_case, 100)
    snapshot = draft(report_case)
    points = [fact for fact in snapshot["facts"] if "/points/" in fact["field"]]
    assert len(points) == 200
    assert not any("left to their registered artifacts" in note for note in snapshot["limitations"])


def test_other_refusals_are_not_retried(report_case, monkeypatch):
    calls = []

    def refuse(run_root, *, long_series=None):
        calls.append(long_series)
        raise manual_reports._error("MANUAL_REPORT_SOURCE_INVALID", "bad")

    monkeypatch.setattr(manual_reports, "_build_manual_report_draft", refuse)
    client, project, run, _ = report_case
    response = client.get(f"/runs/{run.run_id}/manual-reports/draft", params={"project_root": str(project.root)})
    assert response.status_code == 422 and calls == [None]
