"""The displayed method must follow the fitted link through every reader."""
import json

import pytest

from test_v192_results_history import saved_run
from test_v192_results_ratios import samples
from workbench.engine.capabilities import model_label
from workbench.lineage.card_preview import build_card_previews
from workbench.narrative.coefficients import presented_result
from workbench.services.report_sources import collect_report_sources
from workbench.services.results_service import read_model_results


def read(root, name):
    return json.loads((root / (name + ".json")).read_bytes())


@pytest.fixture(scope="module", params=["threshold", "ordered"])
def fitted(request, samples, tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        root = saved_run(tmp_path_factory.mktemp("ordered"), samples, request.param, 5, patch)
    model, = read_model_results(root)
    title = "Ordinal probit regression" if request.param == "threshold" else "Ordinal logistic regression"
    return root, model, title


def test_selector_identifies_the_family_before_the_link_is_chosen():
    assert model_label("ordinal_logit") == "Ordinal regression"


def test_display_name_follows_the_link_in_the_saved_graph_but_the_operation_id_stays_stable(fitted):
    root, model, title = fitted
    graph = read(root, "graph")
    key = "model:" + model["model_id"]
    node = graph["nodes"][key]
    assert node["display_label"] == title + " (primary)"
    assert node["summary"].startswith(title)
    assert any(edge["op"] == "ordinal_logit.fit" and edge["target_id"] == key for edge in graph["edges"].values())


def test_preview_uses_the_fitted_method_on_both_cards(fitted):
    root, model, title = fitted
    key = "model:" + model["model_id"]
    cards = build_card_previews(root, read(root, "graph"), read(root, "run_manifest"), read(root, "run_inputs"),
                                [key, "report:html"])
    assert cards[key]["title"] == title
    assert cards["report:html"]["title"] == title + " results"


def test_report_and_its_narrative_cannot_name_different_links(fitted):
    root, model, title = fitted
    summary = read(root, "diagnostic_summary")
    assert summary["model_identity"]["model_label"] == title
    assert summary["narrative_contract"]["summary"].startswith(title)
    assert presented_result(model, read(root, "run_inputs"))["model_label"] == title


def test_a_manual_report_source_names_the_link_and_keeps_the_role(fitted):
    root, model, title = fitted
    data = dict(run_id=root.name, artifact_id="cleaned_dataset")
    ref = dict(run_id=root.name, artifact_id=model["model_id"], role="primary")
    sources = collect_report_sources(root.parent.parent, data, [ref])
    assert sources["models"][0][1]["model_label"] == "Primary — " + title


def test_earlier_outputs_keep_their_titles_and_explain_the_recorded_link(tmp_path, samples, monkeypatch):
    root = saved_run(tmp_path, samples, "threshold", 4, monkeypatch)
    summary = read(root, "diagnostic_summary")
    assert summary["narrative_contract"]["summary"].startswith("Ordinal logistic regression")
    assert read(root, "graph")["nodes"]["model:ordinal_logit_1"]["display_label"] == "ordinal_logit (primary)"
    prior, = read_model_results(root)
    assert "model_label" not in presented_result(prior, read(root, "run_inputs"))
    review = next(item for item in prior["fit_review"] if item["code"] == "interpretation")
    assert "probit" in review["message"].lower() and "logit" in review["message"].lower()


def test_cut_points_never_become_a_fallback_highlight_even_if_only_a_slope_is_named_const(fitted, tmp_path):
    root, model, _ = fitted
    graph = read(root, "graph")
    name = model["model_id"]
    packet = read(root, "model_results/" + name)
    rows = packet["coefficients"]
    packet["coefficients"] = {"const": rows["x"], "1/2": rows["1/2"], "2/3": rows["2/3"]}
    (tmp_path / "model_results").mkdir()
    (tmp_path / "model_results" / (name + ".json")).write_text(json.dumps(packet))
    cards = build_card_previews(tmp_path, graph, {}, read(root, "run_inputs"), ["report:html"])
    assert cards["report:html"]["report"]["default_term"] == "const"


def test_report_and_agent_tables_distinguish_cuts_and_slopes_with_the_same_text(fitted):
    from workbench.agent.context_tools_support.summaries_results import _bounded_regression_table
    from workbench.report_view_model import build_regression_table

    _, first, _ = fitted
    second = dict(model_type="other", fit_policy_version=5, model_id="second",
                  coefficient_roles={"1/2": "slope"}, coefficients={"1/2": {"estimate": 3.0}})
    for table in (build_regression_table([(m["model_id"], m) for m in (first, second)]),
                  _bounded_regression_table([first, second])):
        rows = [row for row in table["rows"] if row["term"] == "1/2"]
        assert [row["label"] for row in rows] == ["Cut point · 1/2", "1/2"]
        assert rows[0]["models"]["second"] is None and rows[1]["models"][first["model_id"]] is None
        assert rows[0]["models"][first["model_id"]]["parameter_role"] == "cut_point"


def test_plot_labels_are_not_guessed_from_a_term_name(fitted):
    root, model, _ = fitted
    key = "model:" + model["model_id"]
    cards = build_card_previews(root, read(root, "graph"), read(root, "run_manifest"), read(root, "run_inputs"),
                                [key, "report:html"])
    columns = cards["report:html"]["report"]["coefficients"]
    assert {c["term"]: c["parameter_role"] for c in columns} == {
        "x":"slope", "z":"slope", "1/2":"cut_point", "2/3":"cut_point"}
    assert columns[2]["label"] == "Cut point · 1/2"


@pytest.mark.parametrize("case,policy", [("alias", 4), ("weighted", 1), ("threshold", 4), ("threshold", 5), ("probit", 5)])
def test_manual_report_includes_read_only_fit_notices_without_changing_its_snapshot(
    tmp_path, samples, case, policy, monkeypatch
):
    import hashlib
    from fastapi.testclient import TestClient
    from tests.test_report_export import app
    from workbench.services.manual_reports import _digest

    root = saved_run(tmp_path, samples, case, policy, monkeypatch)
    client = TestClient(app)
    path = f"/runs/{root.name}"
    params = {"project_root": str(root.parent.parent)}

    def fingerprints():
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (root / "model_results").glob("*.json")}

    saved = fingerprints()
    model, = client.get(path, params=params).json()["model_results"]
    response = client.get(path + "/manual-reports/draft", params=params)
    assert response.status_code == 200, response.text[:120]
    draft = response.json()
    notice, = draft["method_notices"]
    assert notice["model_id"] == model["model_id"]
    assert notice.get("method_version") == model.get("method_version")
    assert notice.get("method_notice") == model.get("method_notice")
    if policy < 5:
        assert notice["fit_review"] == model["fit_review"] and model["fit_review"]
    else:
        assert notice["fit_policy_version"] == 5 and "fit_review" not in notice
    assert set(notice) <= {"model_id", "model_type", "fit_policy_version", "method_version", "fit_review",
                           "method_notice", "always_treated_excluded", "model_label"}
    snapshot = {key: draft[key] for key in ("run_id", "facts", "figures", "limitations")}
    assert draft["source_fingerprint"] == _digest({"project": str(root.parent.parent.resolve()), **snapshot})
    assert fingerprints() == saved


def test_a_variable_label_does_not_relabel_an_identically_named_cut_point(fitted):
    from workbench.report_view_model import build_regression_table

    _, model, _ = fitted
    table = build_regression_table([(model["model_id"], model)], variable_labels={"x": "Size", "1/2": "Area"})
    labels = {row["term"]: row["label"] for row in table["rows"]}
    assert labels["x"] == "Size" and labels["1/2"] == "Cut point · 1/2"


@pytest.mark.parametrize("role", [[], {}, "other_role", None])
def test_an_unrecognized_role_cannot_become_an_effect_or_a_row_key(role):
    from workbench.agent.context_tools_support.summaries_results import _bounded_regression_table
    from workbench.report_view_model import build_regression_table

    model = dict(model_type="other", fit_policy_version=5, model_id="one",
                 coefficient_roles={"value": role}, coefficients={"value": {"estimate": 3.0}})
    for table in (build_regression_table([("one", model)]), _bounded_regression_table([model])):
        row, = table["rows"]
        assert row["label"] == "Unverified role · value"
        assert row["models"]["one"]["estimate"] == 3.0


@pytest.mark.parametrize("case", [
    "ordered", "threshold", "logit", "probit", "poisson", "negative", "weighted", "weighted-count", "rate",
    "generalized", "log", "did", "interaction", "simple", "switching",
])
def test_manual_text_and_saved_exports_use_the_declared_method_and_effect(tmp_path, samples, case, monkeypatch):
    import io
    import zipfile
    from xml.etree import ElementTree
    from fastapi.testclient import TestClient
    from test_manual_reports import request_for
    from test_v192_results_interpretation import CASES
    from tests.test_report_export import app
    from workbench.services.manual_report_text import render_values

    root = saved_run(tmp_path, samples, case, 5, monkeypatch)
    params = {"project_root": str(root.parent.parent)}
    client = TestClient(app)
    url = f"/runs/{root.name}/manual-reports"
    response = client.get(url + "/draft", params=params)
    assert response.status_code == 200
    draft = response.json()
    version, = draft["method_notices"]
    text = render_values(draft["text"], {fact["id"]: fact for fact in draft["facts"]})
    abstract = text.split("## Research question")[0].lower()
    expected = CASES[case][-1]
    assert expected in abstract
    assert "Fit policy 5" in text and version["fit_policy_version"] == 5
    if case in {"threshold", "ordered"}:
        title = "Ordinal probit regression" if case == "threshold" else "Ordinal logistic regression"
        assert title.lower() in abstract and "Estimator: " + title in text
        assert "ordinal_logit" not in abstract and "Estimator: ordinal_logit" not in text
        assert "Cut point · 1/2" in text and "Cut point · 2/3" in text
        assert "1/2" not in abstract and "2/3" not in abstract
    if case in {"simple", "interaction", "switching"}:
        assert "coefficient for" not in abstract and "60 observations" not in abstract
        assert "units" in abstract
        if case == "switching":
            assert "experimental" in abstract and "ATT" not in text.split("### Estimates")[-1].split("\n\n##")[0]
    if case == "rate":
        assert "log rate" in abstract and "expected count multiplier" not in abstract
    if case in {"probit", "weighted"}:
        assert "odds ratio" not in abstract
    save = client.post(url, params=params, json=request_for(draft, text=draft["text"]))
    assert save.status_code == 200, save.text[:180]
    assert save.json()["record"]["text"] == draft["text"]
    for fmt in ("html", "docx"):
        export = client.get(url + "/mrpt_first/export", params={**params, "format": fmt})
        assert export.status_code == 200
        if fmt == "docx":
            with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
                body = "".join(ElementTree.fromstring(archive.read("word/document.xml")).itertext())
        else:
            body = export.text
        assert expected in body.lower() and "Fit policy 5" in body
        assert "Review before reuse" not in body


def test_historical_manual_draft_keeps_the_saved_names_separate_from_current_warnings(tmp_path, samples, monkeypatch):
    from workbench.services.manual_reports import build_manual_report_draft
    from workbench.services.manual_report_text import render_values

    root = saved_run(tmp_path, samples, "threshold", 4, monkeypatch)
    draft = build_manual_report_draft(root)
    text = render_values(draft["text"], {fact["id"]: fact for fact in draft["facts"]})
    assert "Estimator: ordinal_logit" in text and "Fit policy 5" not in text
    assert "Review before reuse" not in text
    assert any("probit" in r["message"].lower() for r in draft["method_notices"][0]["fit_review"])


def test_aggregate_tables_do_not_align_effects_for_different_target_groups(tmp_path, monkeypatch, samples):
    from workbench.agent.context_tools_support.summaries_results import _bounded_regression_table
    from workbench.report_view_model import build_regression_table, regression_table_export_rows

    saved = {}
    for name in ("simple", "interaction", "switching"):
        root = saved_run(tmp_path, samples, name, 5, monkeypatch)
        record, = read_model_results(root)
        saved[record["model_id"]] = record
    first, second, other = saved
    for table in (build_regression_table(list(saved.items())), _bounded_regression_table(list(saved.values()))):
        rows = [row for row in table["rows"] if row["term"] == "ATT"]
        assert len(rows) == 2
        assert "on the treated" in rows[0]["label"].lower()
        assert "switcher-weighted" in rows[1]["label"].lower() and "experimental" in rows[1]["label"]
        assert rows[0]["models"][other] is None and rows[1]["models"][first] is None and rows[1]["models"][second] is None
        assert rows[1]["models"][other]["estimate"] == saved[other]["coefficients"]["ATT"]["estimate"]
    excel = regression_table_export_rows(build_regression_table(list(saved.items())))
    assert len(excel) == 2 and "switcher-weighted" in excel[1]["label"].lower()
    assert all(entry["fit_policy_version"] == 5 for entry in saved.values())
    assert "switcher-weighted" in (root / "reports/report.html").read_text().lower()


@pytest.mark.parametrize("case", ["simple", "interaction", "switching"])
def test_legacy_aggregate_tables_use_their_original_term_and_receipt(tmp_path, samples, case, monkeypatch):
    from workbench.report_view_model import build_regression_table

    old = saved_run(tmp_path, samples, case, 4, monkeypatch)
    record, = read_model_results(old)
    assert "fit_policy_version" not in record
    row, = build_regression_table([(record["model_id"], record)])["rows"]
    assert row["term"] == row["label"] == "ATT"


@pytest.mark.parametrize("family", ["cs_did", "sa_did", "dcdh"])
@pytest.mark.parametrize("metadata,basis,rows", [
    ({"nobs_basis": "units", "n_rows": 480}, "units", 480),
    ({"nobs_basis": "units", "n_rows": 59}, "units", None),
    ({"nobs_basis": "units", "n_rows": True}, "units", None),
    ({"nobs_basis": "units", "n_rows": 90.2}, "units", None),
    ({"nobs_basis": "units", "n_rows": 10**20}, "units", None),
    ({"nobs_basis": "other", "n_rows": 480}, "unknown", None),
    ({}, "unknown", None),
])
def test_sample_basis_is_reported_consistently_without_guessing_missing_rows(tmp_path, family, metadata, basis, rows):
    from workbench.agent.context_tools_support.summaries_facts import _bounded_persisted_model_facts
    from workbench.agent.context_tools_support.summaries_results import _bounded_regression_table
    from workbench.report_view_model import fit_settings
    from workbench.services.saved_fit_review import review_saved_fits

    model = dict(model_type=family, model_id=family + "_1", nobs=60,
                 coefficients={"ATT": {"estimate": 0.4}}, **metadata)
    original = json.dumps(model)
    for record in (_bounded_regression_table([model])["models"][0], _bounded_persisted_model_facts([model])[0],
                   fit_settings(model)):
        assert record["nobs"] == 60
        assert record.get("nobs_basis") == basis
        assert record.get("n_rows") == rows
    assert json.dumps(model) == original
    review_saved_fits(tmp_path, [model], {"form": {"model_type": family}})
    messages = {item["code"]: item["message"] for item in model.get("fit_review", [])}
    assert ("sample_basis" in messages) is (basis == "unknown")
    if basis == "unknown":
        assert "units" in messages["sample_basis"] and "rows" in messages["sample_basis"]


def test_missing_form_does_not_turn_unidentified_historical_counts_into_rows(tmp_path):
    from workbench.services.saved_fit_review import review_saved_fits

    old = dict(model_type="cs_did", model_id="early", nobs=37, coefficients={"ATT": {"estimate": -1.5}})
    review_saved_fits(tmp_path, [old], {})
    assert "sample_basis" in [note["code"] for note in old.get("fit_review", [])]


def test_exports_never_describe_an_unverified_sample_as_observations(tmp_path):
    from workbench.projects import create_project, create_run
    from workbench.reporting import render_html_report
    from workbench.report_view_model import build_regression_table

    old = dict(model_type="cs_did", nobs=37, coefficients={"ATT": {"estimate": -1.5}})
    project = create_project(tmp_path, "legacy")
    run = create_run(project.root, mode="auto")
    report = dict(title="Sample", facts=[], claims=[], warnings=[], regression_table=build_regression_table([("old", old)]))
    text = render_html_report(report, run.root).read_text()
    assert "37 observations" not in text
    assert "37 (basis unverified)" in text


def test_new_comparisons_of_legacy_columns_do_not_pool_distinct_targets_or_alter_saved_terms():
    from workbench.agent.context_tools_support.summaries_results import _bounded_regression_table
    from workbench.report_view_model import build_regression_table

    old = [dict(model_type=kind, model_id=kind + "_1", coefficients={"ATT": {"estimate": value}})
           for kind, value in (("cs_did", .1), ("dcdh", .3), ("ols", .6))]
    original = json.dumps(old)
    for comparison in (build_regression_table([(m["model_id"], m) for m in old]), _bounded_regression_table(old)):
        assert len(comparison["rows"]) == 3
        assert all(sum(bool(cell) for cell in row["models"].values()) == 1 for row in comparison["rows"])
        assert "on the treated" in comparison["rows"][0]["label"]
        assert "Switcher" in comparison["rows"][1]["label"]
        assert comparison["rows"][2]["label"] == "ATT"
    assert "Switcher" in presented_result(old[1], {})["aggregate_label"]
    assert "aggregate_label" not in presented_result(old[2], {})
    assert json.dumps(old) == original
