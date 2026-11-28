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


def test_registered_figure_captions_survive_html_and_word(report_case):
    import pandas as pd
    from PIL import Image, PngImagePlugin
    from workbench.visualization import create_figures

    from workbench.projects import create_run
    client, project, _, model = report_case
    run = create_run(project.root, mode="auto")
    report_case = (client, project, run, model)
    create_figures(pd.DataFrame(), run.root, numeric_columns=[], time_column=None,
                   model_results=[("ols_1", model)])
    path = run.root / "figures/annotated.png"
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Title", "Daily concentration")
    metadata.add_text("Description", "Concentration (mg/L). Bars show the interquartile range.")
    Image.new("RGB", (30, 20), "white").save(path, pnginfo=metadata)
    register_artifact(run.root, "annotated", path, "figure", "visualization", [])
    snapshot = draft(report_case)
    saved = post(report_case, request_for(snapshot, text="Author's original caption."))
    assert saved.status_code == 200
    url = f"/runs/{run.run_id}/manual-reports/mrpt_first/export"
    for fmt in ("html", "docx"):
        response = client.get(url, params={"project_root": str(project.root), "format": fmt})
        assert response.status_code == 200
        if fmt == "html":
            from html import unescape
            import re
            captions = [unescape(value) for value in re.findall(r"<figcaption>(.*?)</figcaption>", response.text)]
            assert "Author's original caption." in response.text
        else:
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                root = ElementTree.fromstring(archive.read("word/document.xml"))
            captions = ["".join(p.itertext()) for p in root.findall(".//{*}p") if p.find(".//{*}drawing") is not None]
            assert "Author's original caption." in "".join(root.itertext())
        assert len(captions) == 2
        annotated, coefficient = captions
        assert "Daily concentration" in annotated and "mg/L" in annotated and "interquartile range" in annotated
        assert "Coefficient plot" in coefficient and "coef_plot" in coefficient
        assert "confidence" not in coefficient.lower()
        assert all(run.run_id in caption for caption in captions)
