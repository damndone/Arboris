import io
from xml.etree import ElementTree
import zipfile

from test_manual_reports import draft, post, report_case, request_for
from workbench.artifacts import register_artifact, write_json
from workbench.statistical_tests import build_statistics_evidence_packet


def test_registered_test_changes_public_draft_and_exports_as_table(report_case):
    client, project, run, _ = report_case
    before = draft(report_case)["text"]
    result = {"test_id": "contrast", "test_version": 1, "test_type": "welch_t_test",
              "nobs": 24, "statistic": 2.9, "p_value": .008, "effect_size": .7,
              "assumptions": [], "warnings": []}
    packet = build_statistics_evidence_packet([result], dataset_sha256="a" * 64, lineage_parent="stage:raw")
    path = run.root / "statistical_tests/evidence.json"
    write_json(path, packet)
    register_artifact(run.root, "statistics_evidence", path, "statistical_test", "statistical_tests", [])
    snapshot = draft(report_case)
    assert before != snapshot["text"]
    saved = post(report_case, request_for(snapshot, text=snapshot["text"]))
    assert saved.status_code == 200, saved.text
    url = f"/runs/{run.run_id}/manual-reports/mrpt_first/export"
    html = client.get(url, params={"project_root": str(project.root), "format": "html"})
    assert html.status_code == 200
    for value in ("1.25", "welch_t_test", "0.008", "0.7"):
        assert f"<td>{value}</td>" in html.text
    doc = client.get(url, params={"project_root": str(project.root), "format": "docx"})
    assert doc.status_code == 200
    with zipfile.ZipFile(io.BytesIO(doc.content)) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    tables = root.findall(".//{*}tbl")
    assert len(tables) == 2
    assert "0.008" in "".join(tables[1].itertext())


def test_run_metrics_do_not_migrate_between_models(report_case):
    _, _, run, model = report_case
    path = run.root / "model_results/ols_2.json"
    write_json(path, {**model, "model_id": "ols_2", "r_squared": .51})
    register_artifact(run.root, "ols_2", path, "model_result", "econometrics", [])
    summary = run.root / "diagnostic_summary.json"
    write_json(summary, {"run_id": run.run_id, "model_quality": {"metrics": {"r_squared": .99}}})
    register_artifact(run.root, "diagnostic_summary", summary, "metadata", "diagnostics", [])
    snapshot = draft(report_case)
    metrics = [fact for fact in snapshot["facts"] if fact["field"] == "metric/r_squared"]
    assert len(metrics) == 1 and metrics[0]["source"]["node_key"] == "run"
    assert metrics[0]["id"][:12] not in snapshot["text"]
