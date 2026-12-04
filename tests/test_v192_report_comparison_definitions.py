from html.parser import HTMLParser

from workbench.projects import create_project, create_run
from workbench.report_view_model import build_regression_table
from workbench.reporting import render_html_report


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
    run = create_run(create_project(tmp_path, "transport").root, mode="auto")
    page = Reader()
    page.feed(render_html_report({"regression_table": table}, run.root).read_text())
    abstract = " ".join(page.sections["abstract"])
    main = " ".join(page.sections["regression-table"])
    assert "duration" in abstract and "duration_index" in abstract
    assert abstract.count("7.25") == 2
    assert "Same fit and inference settings as Model 1" in main
    assert "Same fit settings as Model 1, different inference" in main
    assert "HC3" in main and "HC1" in main and "90% CI" in main and "36 observations" in main
    assert main.count("90% CI") == 4
