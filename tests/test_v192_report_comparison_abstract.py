"""The hand-written research draft uses the retained count model's own intervals."""
import re
from html.parser import HTMLParser
from xml.etree import ElementTree
from workbench.projects import create_project, create_run
from workbench.report_view_model import build_regression_table, regression_table_export_rows
from workbench.reporting import render_html_report
import json
from fastapi import FastAPI
from fastapi.testclient import TestClient
from workbench.http.manual_report_routes import router
from workbench.orchestrator import run_workflow


def render(tmp_path, name, **content):
    run = create_run(create_project(tmp_path, name).root, mode="auto")
    return render_html_report(content, run.root).read_text()


def report_abstract(page):
    return page.split('<section id="abstract">')[1].split("</section>")[0]


def test_comparison_abstract_and_table_precede_supporting_facts(tmp_path):
    table = build_regression_table([
        ("weekdays", {"nobs_basis": "units", "nobs": 12, "n_rows": 120, "coefficients": {"distance": {"estimate": 1.5, "ci_lower": 0.5, "ci_upper": 2.5}}}),
        ("weekends", {"coefficients": {"distance": {"estimate": -2.75, "ci_lower": -4, "ci_upper": -1}}}),
        ("holidays", {"coefficients": {"distance": {"estimate": 0.25}}}),
    ])
    page = render(tmp_path, "commuting", regression_table=table, facts=["Sources cover three schedules."])
    abstract = report_abstract(page)
    reader = " ".join(" ".join(ElementTree.fromstring(f"<body>{abstract}</body>").itertext()).split())
    assert "weekdays" in reader and "1.5" in reader and "0.5 to 2.5" in reader
    assert "weekends" in reader and "-2.75" in reader and "-4 to -1" in reader
    assert "12 units, 120 rows" in reader
    assert 'href="#regression-table"' in abstract and "3 models" in reader
    assert page.index('id="regression-table"') < page.index("Sources cover three schedules.")
    assert "holidays" in page and "0.25" in page


def test_grouped_table_keeps_source_and_distinguishes_zero_from_missing(tmp_path):
    digest = "a4" * 32
    source = {"run_id": "run1", "artifact_id": "summaries", "step_id": "distances", "sha256": digest}
    summary = {"title": "Mean distance by region", "columns": ["Region", "N", "Mean"],
               "rows": [["North < West", 0, None], ["South", 3, 10.125612345]],
               "notes": ["Only recorded distances are included."], "source": source}
    page = render(tmp_path, "journeys", exploration={"tables": [summary]})
    assert "Mean distance by region" in page
    assert "<th scope=\"col\">Region</th>" in page and "North &lt; West" in page
    assert "<td>0</td>" in page and "<td>—</td>" in page
    assert "10.1256" in page and "Only recorded distances are included." in page
    before_source, source_details = page.split("<summary>Table source</summary>")
    assert digest not in before_source and digest in source_details
    assert "summaries" in source_details and "distances" in source_details


def test_event_time_comparison_shares_axes_and_preserves_unreported_periods(tmp_path):
    columns = ["Event time", "Estimate", "SE", "Pointwise lower", "Pointwise upper",
               "Simultaneous lower", "Simultaneous upper", "Supporting cohorts"]
    common = {"kind": "event_study", "columns": columns, "confidence_level": 0.95,
              "specification": {"outcome": "y", "entity_col": "unit", "time_col": "year", "cohort_col": "cohort"},
              "source": {"run_id": "a", "artifact_id": "saved-diagnostic", "sha256": "ab" * 32},
              "model_source": {"run_id": "a", "artifact_id": "fit-model", "sha256": "cd" * 32}}
    first = {**common, "title": "First design", "overall": {"estimate": 1.25, "pointwise_ci": [0.5, 2]},
             "rows": [[-3, -1, 0.1, -2, 0, -3, 1, 1], [1, 2, 0.3, 1, 3, 0, 4, 3]]}
    second = {**common, "title": "Second design", "overall": {"estimate": 3.75, "pointwise_ci": [2, 5]},
              "rows": [[-1, 0, None, None, None, None, None, 2], [1, 2, 0.5, 0, 4, None, None, 2]]}
    page = render(tmp_path, "policy comparison", exploration={"tables": [first, second]})
    abstract = report_abstract(page)
    assert "1.25" in abstract and "3.75" in abstract and 'href="#event-table-1"' in abstract
    charts = [ElementTree.fromstring("<svg " + piece.split("</svg>")[0] + "</svg>")
              for piece in page.split("<svg ")[1:]]
    assert len(charts) == 2
    points = [chart.findall(".//circle") for chart in charts]
    assert [[p.get("data-time") for p in series] for series in points] == [["-3", "1"], ["-1", "1"]]
    assert points[0][-1].get("cx") == points[1][-1].get("cx")
    assert points[0][-1].get("cy") == points[1][-1].get("cy")
    assert page.rindex("</svg>") < page.index("<table>")
    assert [len(chart.findall(".//line[@class='simultaneous']")) for chart in charts] == [2, 0]
    assert [len(chart.findall(".//line[@class='pointwise']")) for chart in charts] == [2, 1]
    assert "fit-model" in page and "saved-diagnostic" in page


class Reader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sections = {}
        self.section = None

    def handle_starttag(self, tag, attrs):
        if tag == "section":
            self.section = dict(attrs).get("id")

    def handle_data(self, data):
        if self.section and data.strip():
            self.sections.setdefault(self.section, []).append(data.strip())

    def handle_endtag(self, tag):
        if tag == "section":
            self.section = None


def test_compared_columns_show_saved_outcome_inference_and_repeated_definitions(tmp_path):
    base = {
        "model_type": "linear",
        "y_column": "duration",
        "nobs": 36,
        "covariance_estimator": "HC3",
        "inference_config": {"confidence_level": 0.90},
        "dataset_snapshot_fingerprint": "source",
        "analysis_sample_fingerprint": "rows",
        "point_estimation_fingerprint": "design",
        "inference_config_fingerprint": "hc3",
        "coefficients": {
            "distance": {"estimate": 7.25, "std_error": 0.5, "ci_lower": 6.4, "ci_upper": 8.1}
        },
    }
    other = {**base, "y_column": "duration_index", "point_estimation_fingerprint": "other-design"}
    variant = {**base, "covariance_estimator": "HC1", "inference_config_fingerprint": "hc1"}
    legacy = {"model_type": "archived", "coefficients": base["coefficients"]}
    table = build_regression_table([
        ("base", base), ("repeat", dict(base)), ("other", other),
        ("alternate", variant), ("legacy", legacy),
    ])
    page = Reader()
    page.feed(render(tmp_path, "transport", regression_table=table))
    abstract = " ".join(page.sections["abstract"])
    main = " ".join(page.sections["regression-table"])
    assert "duration" in abstract and "duration_index" in abstract
    assert abstract.count("7.25") == 2
    assert "Same fit and inference settings as Model 1" in main
    assert "Same fit settings as Model 1, different inference" in main
    assert "HC3" in main and "HC1" in main and "90% CI" in main and "36 observations" in main
    assert main.count("90% CI") == 4


def test_coefficient_links_resolve_to_the_recorded_field_in_the_correct_run(tmp_path):
    def model(value):
        return {"coefficients": {"distance": {
            "estimate": value, "std_error": 0.06, "source_id": "model_results.linear.coefficients.distance"
        }}}

    table = build_regression_table([("run_a:linear", model(1.23456789)), ("run_b:linear", model(1.23456123))])
    page = render(tmp_path, "distance", regression_table=table)
    abstract = report_abstract(page)
    estimates = re.findall(r'href="#([^"]+)"', abstract)
    assert len(estimates) == len(set(estimates)) == 2
    sources = ElementTree.fromstring('<details>' + page.split('<details id="coefficient-sources">')[1].split('</details>')[0] + '</details>')
    for fragment, (model_id, value) in zip(estimates, [("run_a:linear", 1.23456789), ("run_b:linear", 1.23456123)]):
        group = next(item for item in sources.findall("./ul/li") if model_id in item.text)
        target = group.find(f".//*[@id='{fragment}']")
        assert target is not None
        evidence = " ".join(target.itertext())
        assert str(value) in evidence and "model_results.linear.coefficients.distance" in evidence
        assert page.count(f'href="#{fragment}"') == 2


def test_rounded_coefficient_p_in_html_abstract_and_table(tmp_path):
    coefficients = {
        "mother_educ": {"estimate": 0.0652, "p_value": 0.0},
        "experience": {"estimate": 0.0198, "p_value": 0, "p_value_display": "< 0.0001"},
        "education": {"estimate": 0.0897, "p_value": 0.0},
        "small": {"estimate": 0.3, "p_value": 0.00001234},
        "unreported": {"estimate": 0.2},
    }
    table = build_regression_table([("iv", {"coefficients": coefficients})])
    html = render(tmp_path, "wage", regression_table=table)
    abstract = report_abstract(html)
    assert "p &lt; 0.001." in abstract
    assert "p &lt; 0.0001." in abstract

    body = html.split('id="regression-table"')[1].split("<tbody>")[1].split("</tbody>")[0]
    cells = {row[0].text: row[3].text for row in ElementTree.fromstring(f"<tbody>{body}</tbody>")}
    assert cells == dict(mother_educ="< 0.001", experience="< 0.0001", education="< 0.001",
                         small="1.234e-05", unreported="—")
    rows = regression_table_export_rows(table)
    assert [row["iv p_value"] for row in rows] == [0.0, 0, 0.0, 0.00001234, None]


def test_manual_count_ratios_match_the_saved_intervals(tmp_path):
    root = create_project(tmp_path, "counts").root
    source = tmp_path / "counts.csv"
    rows = zip([11, 5, 3, 2, 18, 3, 2, 1, 5, 27] * 6, [0, 1, 1, 0, 0, 1, 1, 0, 1, 0] * 6,
               [-3, -2, -1, 1, 0, 1, 2, 3, 4, 5] * 6)
    source.write_text("id,y,z,x\n" + "".join(f"{i},{y},{z},{x}\n" for i, (y,z,x) in enumerate(rows)))
    fit = run_workflow(root, [source], mode="auto", model_type="poisson", y="y", x=["z","x"],
                       estimation_engine="v2", covariance="robust")
    assert fit["status"] == "completed"
    app = FastAPI()
    app.include_router(router)
    api = TestClient(app)
    route = f"/runs/{fit['run_id']}/manual-reports"
    params = {"project_root": str(root)}
    draft = api.get(route + "/draft", params=params).json()
    fact_ids = [f["id"] for f in draft["facts"]]
    saved = api.post(route, params=params, json={"id":"mrpt_counts", "title":draft["title"],
        "source_fingerprint":draft["source_fingerprint"], "text":draft["text"], "fact_ids":fact_ids,
        "figure_ids":[f["artifact_id"] for f in draft["figures"]]})
    assert saved.status_code == 200, saved.text
    out = api.get(route + "/mrpt_counts/export", params={**params, "format":"html"})
    assert out.status_code == 200
    article = out.text.split("Registered statistical tests")[0]
    for text in ("log link", "expected count", "IRR and 95% CI", "0.3159", "0.2355", "0.4237", "1.073", "0.9959", "1.156",
                 "95% CI", "includes 1", "below 1", "Log-count coefficient"):
        assert text in article
    first_table = article.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    assert first_table.index("<td>z</td>") < first_table.index("<td>Intercept</td>")
    model_path = root / "runs" / fit["run_id"] / "model_results/poisson_1.json"
    packet = json.loads(model_path.read_bytes())
    for invalid in [{**packet, "irr": {}}, {**packet, "model_type": "logit"},
                    {**packet, "estimation_engine_versions": {}}]:
        assert "count_ratios" not in build_regression_table([("poisson_1", invalid)])["models"][0]

    from workbench.report_research import research_draft
    unmatched = [f for f in draft["facts"] if f["source"]["result_ref"] != "graph.json"]
    generic = research_draft(unmatched, [], [])
    assert "one-unit increase" not in generic and "IRR and 95% CI" not in generic


def test_count_interval_rounded_to_one_has_no_direction_claim():
    import math
    from hashlib import sha256
    from workbench.report_research import research_draft
    from workbench.services.manual_report_text import render_values

    for lower, upper in ((.998, .99996), (1.00004, 1.002), (1.0004, 1.002)):
        log_low, log_high = math.log(lower), math.log(upper)
        beta = (log_low + log_high) / 2
        se = (log_high - log_low) / (2 * 1.959963984540054)
        p = math.erfc(abs(beta / se) / math.sqrt(2))
        assert p < .05
        fields = {"model/id":"poisson_1", "model/model_type":"poisson",
                  "coefficient/x/estimate":beta, "coefficient/x/p_value":p,
                  "coefficient/x/ci_lower":log_low, "coefficient/x/ci_upper":log_high,
                  "model/count_ratios/x/estimate":round(math.exp(beta), 4),
                  "model/count_ratios/x/lower":round(lower, 4), "model/count_ratios/x/upper":round(upper, 4),
                  "param/fit/y":"y", "param/fit/x/0":"x"}
        source = {"run_id":"counts","node_key":"model:poisson_1","result_ref":"model_results:poisson_1"}
        facts = [{"id":"f_"+sha256(key.encode()).hexdigest(), "field":key, "label":key, "value":value,
                  "source":{**source,"result_ref":"graph.json"} if key.startswith("param/") else source}
                 for key, value in fields.items()]
        abstract = research_draft(facts, [], []).split("## Research question")[0]
        text = render_values(abstract, {f["id"]:f for f in facts}).lower()
        assert "95% ci" in text and "multiplier" in text
        assert all(claim not in text for claim in ("includes 1", "above 1", "below 1"))


def test_unit_irr_and_percentage_ignore_mixed_display_scales_and_skip_only_unsupported_terms():
    from math import exp, expm1
    import pytest

    def cell(term, beta, se):
        radius = 1.959963984540054 * se
        return {"estimate": beta, "std_error": se, "ci_lower": beta - radius, "ci_upper": beta + radius,
                "source_id": f"model_results.poisson_1.coefficients.{term}"}

    cells = {term: cell(term, beta, .02) for term, beta in (
        ("Intercept", -.3), ("treatment", .46), ("age", .0092), ("group", .17), ("modifier", .15),
        ("group:modifier", .02), ("broken", .4))}
    cells["broken"]["ci_upper"] = 1.5
    model = {"model_id": "poisson_1", "model_type": "poisson", "engine": "arboris-estimation",
             "covariance_estimator": "HC0", "coefficients": cells,
             "irr": {term: {"irr": round(exp(v["estimate"] * 100), 4),
                            "irr_ci_lower": round(exp(v["ci_lower"]), 4),
                            "irr_ci_upper": round(exp(v["ci_upper"]), 4)} for term, v in cells.items()},
             "estimation_engine_versions": {"requested_engine_version": "v2", "numerical_engine_version": "v2",
                                            "inference_policy_version": "v2"}}

    def view(packet):
        return build_regression_table([("poisson_1", packet)])["models"][0].get("count_ratios", {})

    projected = view(model)
    assert set(projected) == {"treatment", "age"}
    for term, row in projected.items():
        logs = [cells[term][key] for key in ("estimate", "ci_lower", "ci_upper")]
        assert [row[k] for k in ("estimate", "lower", "upper")] == pytest.approx([exp(v) for v in logs])
        assert [row[k] for k in ("percent_change", "percent_lower", "percent_upper")] == pytest.approx(
            [100 * expm1(v) for v in logs])
    assert not view({**model, "confidence_level": .90})
    cells["age"]["source_id"] = cells["treatment"]["source_id"]
    assert set(view(model)) == {"treatment"}


def test_count_abstract_leads_with_registered_focal_percent_or_fitted_order():
    from hashlib import sha256
    from workbench.report_research import research_draft
    from workbench.services.manual_report_text import render_values

    owner = {"run_id": "study", "node_key": "model:poisson_1", "result_ref": "model_results:poisson_1"}
    fields = {"model/id": "poisson_1", "model/model_type": "poisson", "model/nobs": 90,
              "param/fit/y": "count", "param/fit/x/0": "a", "param/fit/x/1": "b",
              "param/e:role:count:outcome/role": "outcome",
              "param/e:role:a:covariates/role": "covariates",
              "param/e:role:b:focal/role": "focal"}
    for term, pct in (("a", 10), ("b", -20)):
        fields[f"coefficient/{term}/estimate"] = .1
        fields.update({f"model/count_ratios/{term}/{key}": value for key, value in
                       zip(("estimate", "lower", "upper", "percent_change", "percent_lower", "percent_upper"),
                           (1 + pct / 100, .7, 1.3, pct, -30, 30))})

    def abstract():
        facts = [{"field": k, "id": "f_"+sha256(k.encode()).hexdigest(), "label": k, "value": v,
                  "source": {**owner, "result_ref": "graph.json"} if k.startswith("param/") else owner}
                 for k, v in fields.items()]
        text = research_draft(facts, [], []).split("## Research question", 1)[0]
        return render_values(text, {f["id"]: f for f in facts}).rstrip().splitlines()[2:]

    lead, sample, caution = abstract()
    assert "**b** at the same value of **a**" in lead and "-20%" in lead and "95% CI -30% to 30%" in lead
    assert "90 observations" in sample and "causality" in caution
    assert "multiplier" not in lead and "interval is" not in lead and "group" not in lead
    for key in list(fields):
        if key.startswith("param/e:role:"):
            del fields[key]
    assert "**a** at the same value of **b**" in abstract()[0] and "+10%" in abstract()[0]
    for key in list(fields):
        if "/percent_" in key:
            del fields[key]
    assert "multiplier of 1.1" in abstract()[0] and "95% CI" in abstract()[0]
