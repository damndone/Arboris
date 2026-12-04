from xml.etree import ElementTree

from workbench.projects import create_project, create_run
from workbench.report_view_model import build_regression_table
from workbench.reporting import render_html_report


def test_comparison_abstract_and_table_precede_supporting_facts(tmp_path):
    run = create_run(create_project(tmp_path, "commuting").root, mode="auto")
    table = build_regression_table([
        ("weekdays", {"nobs_basis": "units", "nobs": 12, "n_rows": 120, "coefficients": {"distance": {"estimate": 1.5, "ci_lower": 0.5, "ci_upper": 2.5}}}),
        ("weekends", {"coefficients": {"distance": {"estimate": -2.75, "ci_lower": -4, "ci_upper": -1}}}),
        ("holidays", {"coefficients": {"distance": {"estimate": 0.25}}}),
    ])
    page = render_html_report({"regression_table": table, "facts": ["Sources cover three schedules."]}, run.root).read_text()
    abstract = page.split('<section id="abstract">')[1].split("</section>")[0]
    reader = " ".join(" ".join(ElementTree.fromstring(f"<body>{abstract}</body>").itertext()).split())
    assert "weekdays" in reader and "1.5" in reader and "0.5 to 2.5" in reader
    assert "weekends" in reader and "-2.75" in reader and "-4 to -1" in reader
    assert "12 units, 120 rows" in reader
    assert 'href="#regression-table"' in abstract and "3 models" in reader
    assert page.index('id="regression-table"') < page.index("Sources cover three schedules.")
    assert "holidays" in page and "0.25" in page


def test_grouped_table_keeps_source_and_distinguishes_zero_from_missing(tmp_path):
    run = create_run(create_project(tmp_path, "journeys").root, mode="auto")
    digest = "a4" * 32
    source = {"run_id": "run1", "artifact_id": "summaries", "step_id": "distances", "sha256": digest}
    summary = {"title": "Mean distance by region", "columns": ["Region", "N", "Mean"],
               "rows": [["North < West", 0, None], ["South", 3, 10.125612345]],
               "notes": ["Only recorded distances are included."], "source": source}
    page = render_html_report({"exploration": {"tables": [summary]}}, run.root).read_text()
    assert "Mean distance by region" in page
    assert "<th scope=\"col\">Region</th>" in page and "North &lt; West" in page
    assert "<td>0</td>" in page and "<td>—</td>" in page
    assert "10.1256" in page and "Only recorded distances are included." in page
    before_source, source_details = page.split("<summary>Table source</summary>")
    assert digest not in before_source and digest in source_details
    assert "summaries" in source_details and "distances" in source_details


def test_event_time_comparison_shares_axes_and_preserves_unreported_periods(tmp_path):
    run = create_run(create_project(tmp_path, "policy comparison").root, mode="auto")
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
    page = render_html_report({"exploration": {"tables": [first, second]}}, run.root).read_text()
    abstract = page.split('<section id="abstract">')[1].split("</section>")[0]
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
