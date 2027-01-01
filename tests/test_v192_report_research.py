import io
from xml.etree import ElementTree
import zipfile

from test_manual_reports import draft, post, report_case, request_for
from workbench.artifacts import register_artifact, write_json
from workbench.statistical_tests import build_statistics_evidence_packet
from workbench.report_research import _specification_sentence
from workbench.report_view_model import build_regression_table, build_report_view_model
from workbench.reporting import render_html_report
from workbench.services.manual_report_text import render_values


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


def test_linear_association_requires_registered_plain_terms_and_family(report_case):
    _, _, run, model = report_case
    path = run.root / "model_results/ols_1.json"
    model["coefficients"]["x"]["estimate"] = -1.25
    model["coefficients"]["x"].update(ci_lower=-1.65, ci_upper=-.85)
    for formula, family, admitted in [
        ("Q('outcome') ~ Q('x')", "ols", True),
        ("outcome ~ x * z", "ols", False),
        ("outcome ~ np.log(x)", "ols", False),
        ("np.log(outcome) ~ x", "ols", False),
        ("outcome ~ x", "logit", False),
        ("different ~ x", "ols", False),
        ("outcome ~ x + absent", "ols", False),
    ]:
        model.update(formula=formula, model_type=family)
        from workbench.artifact_index import artifact_index_transaction
        with artifact_index_transaction(run.root) as index:
            index["artifacts"] = [r for r in index["artifacts"] if r["artifact_id"] != "ols_1"]
        write_json(path, model)
        register_artifact(run.root, "ols_1", path, "model_result", "econometrics", [])
        snap = draft(report_case)
        body = render_values(snap["text"], {f["id"]: f for f in snap["facts"]})
        assert ("one-unit increase" in body) == admitted
        if admitted:
            assert "lower" in body and "-1.25" in body and "one-unit increase in **x**" in body
            assert "kWh" not in body and "degrees" not in body
        assert "the reported interval for" not in body
        assert "- **x**:" not in body


def test_linear_slopes_condition_on_registered_other_term_and_link_explicit_units():
    from workbench.report_research import _linear_associations

    def fact(value, key):
        return {"value": value, "id": key}

    graph = {}
    for term, role in [("daily", "outcome"), ("temp", "focal"), ("area", "covariates")]:
        graph[f"param/e:role:{term}:{role}/role"] = fact(role, term)
    graph["param/e:role:daily:outcome/unit"] = fact("kWh", "f_1234567890")
    graph["param/e:role:temp:focal/unit"] = fact("°C", "f_2345678901")
    model = {"model/model_type":fact("ols_robust", "family"), "inference/formula":fact("daily ~ temp + area", "formula")}
    coefs = {"temp":{"estimate":fact(.65, "f_3456789012")}, "area":{"estimate":fact(.08, "f_4567890123")}}
    temp, area = _linear_associations(model, graph, coefs)
    assert "same value of **area**" in temp and "same value of **temp**" in area
    assert "[[v:f_2345678901]]" in temp and "[[v:f_1234567890]]" in temp
    assert "[[v:f_2345678901]]" not in area


def test_reader_opens_with_bound_results_and_separate_provenance(report_case):
    snap = draft(report_case)
    body = render_values(snap["text"], {f["id"]:f for f in snap["facts"]})
    assert body.startswith("## Abstract")
    abstract = body.split("\n## ", 1)[0]
    assert all(t in abstract for t in ["24", "x", "1.25", "0.85", "1.65", "0.004"])
    saved = post(report_case, request_for(snap, text=snap["text"]))
    assert saved.status_code == 200
    client, project, run, _ = report_case
    route = f"/runs/{run.run_id}/manual-reports/mrpt_first/export"
    html = client.get(route, params={"format":"html","project_root":str(project.root)}).text
    assert "<details" in html and "Evidence behind the numbers" in html
    assert "<h2>Abstract</h2>" in html and html.index("<h2>Abstract") < html.index("<table>")
    docx = client.get(route, params={"format":"docx","project_root":str(project.root)})
    with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
        assert "word/styles.xml" in archive.namelist()


def test_automatic_report_separates_sources_and_reports_stored_interval(report_case):
    _, _, run, model = report_case
    source = "sha256:" + "ab" * 32
    model["coefficients"]["x"]["source_id"] = source
    table = build_regression_table([("ols_1", model)])
    html = render_html_report({"title":"Run report","regression_table":table}, run.root).read_text()
    assert '<section id="abstract">' in html
    abstract = html.split('<section id="abstract">',1)[1].split("</section>",1)[0]
    assert "1.25" in abstract and "0.85" in abstract and "0.004" in abstract
    reg = html.split('<section id="regression-table"',1)[1].split("</section>",1)[0]
    assert source not in reg and source in html
    assert "95% CI" not in reg and "1.65" in reg


def test_empty_draft_abstract_states_evidence_gap():
    from workbench.report_research import research_draft
    text = research_draft([],[],[])
    assert text.startswith("## Abstract") and "No fitted model" in text.split("\n## ",1)[0]


def test_cited_fact_ids_read_as_compact_references_in_html_and_word(report_case):
    _, _, run, _ = report_case
    from workbench.report_export import export_report

    fact_id = "f_" + "ab12" * 16
    source = f"# Findings\n\nThe estimate is 1.25 [[c:{fact_id}]].\n\n| Estimate |\n| --- |\n| 1.25 [[c:{fact_id}]] |"
    page = export_report(run.root, markdown=source, figures=[], format="html")[0].decode()
    reader, appendix = page.split("<details", 1)
    assert fact_id not in reader and "[[c:" not in reader
    assert reader.count("[1]") == 2 and appendix.count(fact_id) == 1
    doc = export_report(run.root, markdown=source, figures=[], format="docx")[0]
    with zipfile.ZipFile(io.BytesIO(doc)) as archive:
        xml = ElementTree.fromstring(archive.read("word/document.xml"))
    texts = "".join(xml.itertext())
    reader, appendix = texts.split("Supporting material and provenance", 1)
    assert fact_id not in reader and reader.count("[1]") == 2
    assert appendix.count(fact_id) == 1


def test_logit_default_reports_use_log_odds_and_nested_results_headings(report_case):
    from workbench.artifact_index import artifact_index_transaction

    _, _, run, model = report_case
    model["model_type"] = "logit"
    path = run.root / "model_results/ols_1.json"
    with artifact_index_transaction(run.root) as index:
        index["artifacts"] = [r for r in index["artifacts"] if r["artifact_id"] != "ols_1"]
    write_json(path, model)
    register_artifact(run.root, "ols_1", path, "model_result", "econometrics", [])
    text = draft(report_case)["text"]
    assert "log-odds" in text.split("## Research",1)[0]
    assert "## Results\n\n### logit" in text

    summary = {"model_identity":{"model_family":"logit","model_label":"Logistic regression","y_variable":"event"},
               "coefficients_summary":{"rows":[{"variable":"x","estimate":1.25,"template_key":"coef_continuous_association"}]}}
    vm = build_report_view_model(summary,run.root,regression_table=build_regression_table([("ols_1",model)]))
    page = render_html_report(vm,run.root).read_text()
    assert "log-odds" in page.split('<section id="abstract">',1)[1].split("</section>",1)[0]
    interpretation = vm["coefficient_interpretations"][0]["text"]
    assert "log-odds" in interpretation and "average change" not in interpretation


def test_manual_evidence_index_is_lossless_but_ids_are_outside_reader_text(report_case):
    import json
    from html.parser import HTMLParser

    snap = draft(report_case)
    by_field = {fact["field"]:fact for fact in snap["facts"]}
    effect = by_field["coefficient/x/estimate"]
    p_value = by_field["coefficient/x/p_value"]
    body = f"Effect [[v:{effect['id']}]]. Evidence [[c:{p_value['id']}]] and [[c:{effect['id']}]]."
    saved = post(report_case, request_for(snap, text=body))
    assert saved.status_code == 200
    client, project, run, _ = report_case
    route = f"/runs/{run.run_id}/manual-reports/mrpt_first/export"
    def export(fmt):
        response = client.get(route, params={"format":fmt,"project_root":str(project.root)})
        assert response.status_code == 200
        return response
    class ReadPage(HTMLParser):
        def __init__(self):
            super().__init__()
            self.visible = []
            self.index = None
        def handle_data(self, value):
            self.visible.append(value)
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "meta" and attrs.get("name") == "workbench-evidence-index":
                self.index = json.loads(attrs["content"])
    page = ReadPage()
    page.feed(export("html").text)
    with zipfile.ZipFile(io.BytesIO(export("docx").content)) as archive:
        document = ElementTree.fromstring(archive.read("word/document.xml"))
        part = ElementTree.fromstring(archive.read("customXml/item1.xml"))
        assert json.loads(part.text) == page.index
        assert b"../customXml/item1.xml" in archive.read("word/_rels/document.xml.rels")
    assert page.index["facts"] == {"1":p_value,"2":effect}
    assert page.index["source_fingerprint"] == snap["source_fingerprint"]
    for text in [" ".join(page.visible), "".join(document.itertext())]:
        assert "Evidence [1] and [2]" in text
        assert "Fitted model" in text and "Estimate" in text and "Evidence behind the numbers" in text
        assert effect["id"] not in text and p_value["id"] not in text


def test_logit_main_effects_discriminate_continuous_contrasts_and_interactions(tmp_path):
    rows = [{"variable":"size","estimate":-.34,"template_key":"coef_continuous_association"},
            {"variable":"C(Q('region'))[T.West]","level":"West","estimate":.72,"template_key":"coef_categorical"}]
    summary = {"model_identity":{"model_family":"logit","x_variables":["size","region"]},
               "coefficients_summary":{"rows":rows}}
    def explanations():
        return [r["text"] for r in build_report_view_model(summary,tmp_path)["coefficient_interpretations"]]
    continuous, categorical = explanations()
    assert "one-unit increase in size" in continuous and "-0.3400" in continuous and "log-odds" in continuous
    assert "West" in categorical and "reference category" in categorical and "log-odds" in categorical
    assert "reference category (1)" not in categorical and "one-unit increase" not in categorical
    rows.append({"variable":"size:C(Q('region'))[T.West]","estimate":.11})
    assert all("one-unit increase" not in s for s in explanations())
    assert all("log-odds" in s for s in explanations())
    rows[-1]["variable"] = "C(Q('region'))[T.West]:C(Q('region'))[T.North]"
    assert all("one-unit increase" not in s for s in explanations())


def test_regression_column_headers_group_models_and_preserve_source_labels(tmp_path):
    run = "20261130_182634_137552_1c73f94e"
    (tmp_path / "artifacts_index.json").write_text('{"artifacts":[]}')
    packet = {"model_type": "logit", "model_label": f"primary — logit ({run})",
              "coefficients": {"x": {"estimate": .1, "std_error": .01, "p_value": .006,
                                     "ci_lower": .08, "ci_upper": .12}}}
    models = [(run + ":logit_1", packet)]
    for count in (1, 2):
        if count == 2:
            models.append((run + ":logit_2", {**packet, "model_label": "Sensitivity (adjusted)"}))
        table = build_regression_table(models)
        html = render_html_report({"regression_table": table}, tmp_path).read_text()
        section = html.split('<section id="regression-table"')[1].split("</section>")[0]
        sources = html.split('<details id="coefficient-sources">')[1].split("</details>")[0]
        assert run not in section
        assert section.count("primary — logit") == 1
        assert "primary — logit" in sources and run + ":logit_1" in sources
        for caption in ("Estimate", "Std. error", "p-value", "Confidence interval"):
            assert section.count(">" + caption + "</th>") == count
        if count == 2:
            assert section.count('scope="colgroup"') == 2 and section.count('colspan="4"') == 2
            for label in ("Model 1", "Model 2", "Sensitivity (adjusted)"):
                assert label in section and label in sources


def test_analysis_history_keeps_failures_and_uncertainty_visible_and_ids_in_details(tmp_path):
    (tmp_path / "artifacts_index.json").write_text('{"artifacts":[]}')
    row = {"operation_id": "postestimation.discrete_change", "step_id": "compare-private-step",
           "record_id": "private-operation-id", "run_id": "private-run-id", "question_id": None,
           "status": "failed", "verification": "unverified", "reason": "criteria_not_fixed"}
    pre = {**row, "status": "completed", "verification": "verified",
           "specification_event_id": "private-event-id", "reason": "fixed_before_related_results"}
    data = {"research_specifications": {"pre_specified": [pre], "exploratory": [row]},
            "causal_caution": "A causal effect cannot be established.", "critical_errors": [],
            "cautions": [{"text": "Sensitivity remains uncertain."}]}

    def sections():
        doc = render_html_report(data, tmp_path).read_text()
        assert data["causal_caution"] in doc
        history = doc.split('<section id="research-specifications">')[1].split("</section>")[0]
        return history.split('<details id="analysis-history-records">')

    summary, details = sections()
    for text in ("same source data", "Pre-specified steps: 1", "Exploratory steps: 1",
                 "Unverified classifications: 1", "Failed", "Finite probability change"):
        assert text in summary
    for text in ("compare-private-step", "private-operation-id", "private-run-id", "private-event-id",
                 "criteria_not_fixed", "Unassigned"):
        assert text not in summary and text in details
    data["research_specifications"] = {"pre_specified": [], "exploratory": [{**row, "status": "refused"}]}
    summary, _ = sections()
    assert "Pre-specified steps: 0" in summary and "Refused" in summary
    assert "Unverified classifications: 1" in summary


def test_shared_test_assumptions_keep_per_comparison_sources_and_exceptions(report_case):
    client, project, run, _ = report_case
    baseline = {"test_type": "welch_t_test", "test_version": 1, "nobs": 24, "statistic": 2.9,
                "p_value": .008, "effect_size": .7, "warnings": ["limited support"]}
    assumptions = [["independent observations", "equal variances"], ["independent observations", "equal variances"],
                   ["independent observations", "unequal variances"]]
    results = [dict(baseline, test_id=f"contrast_{i}", assumptions=items) for i, items in enumerate(assumptions)]
    packet = build_statistics_evidence_packet(results, dataset_sha256="a" * 64, lineage_parent="stage:raw")
    path = run.root / "statistical_tests/evidence.json"
    write_json(path, packet)
    register_artifact(run.root, "statistics_evidence", path, "statistical_test", "statistical_tests", [])
    snapshot = draft(report_case)
    facts = {f["id"]: f for f in snapshot["facts"]}
    body = render_values(snapshot["text"], facts).split("### Registered statistical tests")[1]
    assert body.count("independent observations") == 1
    assert body.count(": equal variances") == 2 and body.count(": unequal variances") == 1
    assert body.count("limited support") == 3
    sources = [f for f in facts.values() if f["value"] == "independent observations"]
    assert len(sources) == 3
    for fact in sources:
        index = int(fact["field"].split("/")[2])
        row = next(line for line in body.splitlines() if line.startswith(f"| contrast_{index} "))
        assert f"[[c:{fact['id']}]]" in row
    saved = post(report_case, request_for(snapshot, text=snapshot["text"]))
    assert saved.status_code == 200, saved.text
    exported = client.get(f"/runs/{run.run_id}/manual-reports/mrpt_first/export",
                          params={"project_root": str(project.root), "format": "html"})
    assert exported.status_code == 200
    assert all(fact["id"] in exported.text for fact in sources)
    import re
    from html import unescape
    import json
    index = json.loads(unescape(re.search(r'<meta name="workbench-evidence-index" content="([^"]+)">', exported.text)[1]))
    visible, appendix = exported.text.split("<body>", 1)[1].split('<details class="appendix">', 1)
    assert visible.count("independent observations") == 1 and appendix.count("independent observations") == 3
    assert "[[c:" not in visible and "[[v:" not in visible and not re.search(r"f_[0-9a-f]{10,}", visible)
    for number, fact in index["facts"].items():
        if fact["value"] == "independent observations":
            test_number = fact["field"].split("/")[2]
            row = re.search(rf"<tr><td>contrast_{test_number}</td>(.*?)</tr>", visible)[1]
            assert row.endswith(f"<td>[{number}]</td>")


def _formula(value):
    return {"id": "f" * 64, "value": value}


def _model_id():
    return {"id": "a" * 64, "value": "ols_1"}


def test_the_recorded_formula_is_stated_in_words_and_cited_not_printed():
    ols = _specification_sentence(_model_id(), _formula("Q('wage') ~ Q('educ') + Q('age') + Q('momeduc')"), True)
    iv = _specification_sentence(_model_id(), _formula("wage ~ 1 + age + momeduc + [educ ~ dist]"), True)

    assert ols == ("The specification for [[v:aaaaaaaaaaaa]] models **wage** as a function of **educ**, **age** "
                   f"and **momeduc**, with an intercept [[c:{'f' * 64}]].")
    assert "~" not in ols and "Q(" not in ols
    assert iv.startswith("The specification for [[v:aaaaaaaaaaaa]] models **wage** as a function of **age**, "
                         "**momeduc** and **educ**, with **educ** instrumented by **dist** and an intercept")


def test_an_unreadable_formula_keeps_the_recorded_text():
    assert _specification_sentence(_model_id(), _formula("wage"), False) is None
    assert _specification_sentence(_model_id(), _formula("~ educ"), False) is None


def test_the_draft_shows_the_adjusted_p_value_of_each_test_and_how_it_was_adjusted(report_case):
    _, _, run, _ = report_case
    row = {"test_type": "cohens_d", "test_version": 1, "nobs": 24, "statistic": 2.1, "effect_size": .7,
           "assumptions": [], "warnings": [], "correction_method": "fdr_bh"}
    packet = build_statistics_evidence_packet(
        [dict(row, test_id="pair_a", p_value=.031, p_value_corrected=.093),
         dict(row, test_id="pair_b", p_value=.44, p_value_corrected=.47)],
        dataset_sha256="a" * 64, lineage_parent="stage:raw")
    packet["multiple_comparison_policy"] = "Benjamini-Hochberg within this family."
    path = run.root / "statistical_tests/evidence.json"
    write_json(path, packet)
    register_artifact(run.root, "statistics_evidence", path, "statistical_test", "statistical_tests", [])
    snapshot = draft(report_case)
    body = render_values(snapshot["text"], {f["id"]: f for f in snapshot["facts"]}).split("### Registered statistical tests")[1]
    assert "Adjusted p: Benjamini-Hochberg within this family." in body
    header = next(line for line in body.splitlines() if line.startswith("| Comparison"))
    column = [cell.strip() for cell in header.split("|")].index("Adjusted p")
    for name, adjusted in (("pair_a", "0.093"), ("pair_b", "0.470")):
        cells = next(line for line in body.splitlines() if line.startswith(f"| {name} ")).split("|")
        assert cells[column].strip() == adjusted, "Show the adjusted p-value beside the raw one, as Tables does"
