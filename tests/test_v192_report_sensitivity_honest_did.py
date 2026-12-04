import json
from copy import deepcopy
from pathlib import Path

from test_manual_reports import draft, post, report_case, request_for
from workbench.artifacts import register_artifact, write_json
from workbench.projects import create_run
from workbench.report_research import research_draft
from workbench.services.manual_report_text import render_values


def test_registered_post_average_sensitivity_in_offline_report(report_case):
    client, project, _, _ = report_case
    run = create_run(project.root, mode="auto")
    case = client, project, run, None
    model = {"model_id": "cs_did_1", "model_type": "cs_did", "coefficients": {"ATT": {"estimate": .12, "std_error": .04}}}
    model_path = run.root / "model_results/cs_did_1.json"
    write_json(model_path, model)
    register_artifact(run.root, "cs_did_1", model_path, "model_result", "econometrics", ["cleaned_dataset"])
    oracle = json.loads((Path(__file__).parent / "fixtures/honest_did/honest_rm.json").read_text())
    path = run.root / "cs_did.json"
    packet = {"aggregations": {"simple": {"overall": .12, "overall_se": .04}}, "honest_did": {
        "rm": {"status": "ok", "mbar_grid": oracle["mbar_grid"], "post_average": {"results": oracle["rm_avg"]}},
        "sd": {"status": "not_available", "reason": "HONEST_DEGENERATE_SIGMA"}}}
    write_json(path, packet)
    assert "HonestDiD" not in draft(case)["text"]
    register_artifact(run.root, "cs_did", path, "model_diagnostic", "econometrics", ["cleaned_dataset"])
    snapshot = draft(case)
    assert "### HonestDiD sensitivity" in snapshot["text"]
    saved = post(case, request_for(snapshot, text=snapshot["text"]))
    assert saved.status_code == 200, saved.text
    export = client.get(f"/runs/{run.run_id}/manual-reports/mrpt_first/export",
                        params={"project_root": str(project.root), "format": "html"})
    assert export.status_code == 200
    for expected in ("post-treatment average", "Relative magnitude", "Smoothness", "HONEST_DEGENERATE_SIGMA",
                     "-0.358", "0.5837", "cs_did.json", "parallel trends"):
        assert expected in export.text
    assert "reported endpoints span zero at Mbar = 0, 0.5, 1, 1.5, 2" in export.text
    mismatched = deepcopy(snapshot["facts"])
    next(fact for fact in mismatched if fact["field"] == "family/evidence_ref/model_id")["value"] = "other"
    assert "### HonestDiD sensitivity" not in research_draft(mismatched, [], [])

    incompatible = deepcopy(snapshot["facts"])
    next(fact for fact in incompatible if fact["field"] == "family/overall/estimate")["value"] = .99
    assert "### HonestDiD sensitivity" not in research_draft(incompatible, [], [])
    write_json(path, {})
    changed = client.get(f"/runs/{run.run_id}/manual-reports/draft", params={"project_root": str(project.root)})
    assert changed.status_code == 409

    run = create_run(project.root, mode="auto")
    case = client, project, run, None
    model_path = run.root / "model_results/cs_did_1.json"
    write_json(model_path, model)
    register_artifact(run.root, "cs_did_1", model_path, "model_result", "econometrics", ["cleaned_dataset"])
    path = run.root / "cs_did.json"
    sd = json.loads((Path(__file__).parent / "fixtures/honest_did/flci_sd.json").read_text())
    packet["honest_did"]["sd"] = {"status": "ok", "method": "FLCI", "m_grid": sd["Mvec"],
                                  "post_average": {"results": sd["results"]}}
    packet["honest_did"]["rm"]["post_average"]["results"][0].update(lb=None, ub=None)
    rm_rows = packet["honest_did"]["rm"]["post_average"]["results"]
    rm_rows[1].update(lb=.09744, ub=2.95)
    rm_rows[2].update(lb=-1.781, ub=2.95)
    rm_rows[3].update(lb=-2, ub=-.25)
    rm_rows[4].update(lb=0, ub=.5)
    write_json(path, packet)
    register_artifact(run.root, "cs_did", path, "model_diagnostic", "econometrics", ["cleaned_dataset"])
    updated = draft(case)
    text = render_values(updated["text"], {f["id"]: f for f in updated["facts"]})
    assert "Endpoints unavailable" in text and "-0.9337 to 1.176" in text
    assert "reported bounds exclude zero at Mbar = 0.5, 1.5" in text
    assert "reported endpoints span zero at Mbar = 1" in text
    assert "zero is a reported endpoint at Mbar = 2" in text
    assert "interval includes zero at M = 0, 0.3753" in text
    assert "interval includes zero at Mbar" not in text
