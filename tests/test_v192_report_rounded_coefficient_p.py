from xml.etree import ElementTree

from workbench.projects import create_project, create_run
from workbench.reporting import render_html_report
from workbench.report_view_model import build_regression_table, regression_table_export_rows


def test_rounded_coefficient_p_in_html_abstract_and_table(tmp_path):
    run = create_run(create_project(tmp_path, "wage").root, mode="auto")
    coefficients = {
        "mother_educ": {"estimate": 0.0652, "p_value": 0.0},
        "experience": {"estimate": 0.0198, "p_value": 0, "p_value_display": "< 0.0001"},
        "education": {"estimate": 0.0897, "p_value": 0.0},
        "small": {"estimate": 0.3, "p_value": 0.00001234},
        "unreported": {"estimate": 0.2},
    }
    table = build_regression_table([("iv", {"coefficients": coefficients})])
    html = render_html_report({"regression_table": table}, run.root).read_text()
    abstract = html.split('<section id="abstract">')[1].split("</section>")[0]
    assert "p &lt; 0.001." in abstract
    assert "p &lt; 0.0001." in abstract

    body = html.split('id="regression-table"')[1].split("<tbody>")[1].split("</tbody>")[0]
    cells = {row[0].text: row[3].text for row in ElementTree.fromstring(f"<tbody>{body}</tbody>")}
    assert cells == dict(mother_educ="< 0.001", experience="< 0.0001", education="< 0.001",
                         small="1.234e-05", unreported="—")
    rows = regression_table_export_rows(table)
    assert [row["iv p_value"] for row in rows] == [0.0, 0, 0.0, 0.00001234, None]
