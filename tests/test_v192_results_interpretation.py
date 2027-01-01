"""Read a coefficient on its own scale, in the HTML, the summary and the claims."""
import html
import json
from pathlib import Path

import pandas as pd
import pytest

from test_diagnostic_summary import diagnostic_example
from test_v192_results_ratios import samples
from test_v192_survey_models import DESIGN
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.narrative.claims import build_claims
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.report_view_model import build_report_view_model


PANEL = dict(entity_col="firm", time_col="period", did_mode="cohort", did_cohort_col="first")
CASES = {
    "probit": ("flags", "probit", "yes", ["binary"], {}, "probit index"),
    "logit": ("units_id", "logit", "yes", ["u"], {}, "log-odds"),
    "generalized": ("units_id", "glm:binomial", "yes", ["u"], {}, "log-odds"),
    "poisson": ("units_id", "poisson", "visits", ["small"], {}, "expected count"),
    "negative": ("units_id", "negative_binomial", "visits", ["small"], {}, "expected count"),
    "rate": ("units_id", "poisson", "visits", ["small", "exposure"], {}, "rate"),
    "log": ("units_id", "glm:poisson", "visits", ["tiny"], {}, "expected count"),
    "weighted": ("survey", "probit", "chosen", ["x1", "x2"], DESIGN, "probit index"),
    "weighted-count": ("survey", "poisson", "visits", ["x1", "x2"], DESIGN, "expected count"),
    "ordered": ("ordered", "ordinal_logit", "three", ["x", "z"], {}, "cumulative log-odds"),
    "threshold": ("ordered", "ordinal_logit", "three", ["x", "z"], {"model_options": {"link": "probit"}}, "probit index"),
    "did": ("event", "did", "amount", ["x"], PANEL, "treatment contrast"),
    "simple": ("event", "cs_did", "amount", ["x"], PANEL, "average treatment effect on the treated"),
    "interaction": ("event", "sa_did", "amount", ["x"], PANEL, "average treatment effect on the treated"),
    "switching": ("switch", "dcdh", "y", [], dict(entity_col="id", time_col="year", did_treatment_path="d"),
                  "switcher-weighted"),
}


def data_for_reports(samples):
    fixtures = Path(__file__).parent / "fixtures"
    return {**samples, "ordered": pd.read_csv(fixtures / "ordered_cut_points/ordered.csv", float_precision="round_trip"),
            "switch": pd.read_csv(fixtures / "dcdh/panel_nonabsorbing.csv", float_precision="round_trip")}


def read_run(parent, samples, case):
    name, model, y, x, options, _ = CASES[case]
    project = create_project(parent, case).root
    source = parent / (case + ".csv")
    data_for_reports(samples)[name].to_csv(source, index=False)
    record = run_workflow(project, [source], mode="auto", model_type=model, y=y, x=x, **options)
    root = project / "runs" / record["run_id"]
    assert record["status"] == "completed", (root / "errors.json").read_text()
    packet = json.loads((root / "model_results" / (model.split(":")[0] + "_1.json")).read_bytes())
    summary = json.loads((root / "diagnostic_summary.json").read_bytes())
    content = (root / "reports/report.html").read_text()
    section = html.unescape(content.split('id="coefficient-interpretation"', 1)[1].split("</section>")[0])
    return packet, summary, section


@pytest.mark.parametrize("case", CASES)
def test_the_same_term_is_explained_consistently_across_outputs(samples, tmp_path, case):
    packet, summary, section = read_run(tmp_path, samples, case)
    expected = CASES[case][-1]
    assert expected in section.lower()
    assert "average change of" not in section and "average difference of" not in section
    rows = summary["coefficients_summary"]["rows"]
    claims = build_claims([packet], [], model_type=packet["model_type"])
    texts = [claim["claim"] for claim in claims]
    assert any(expected in text.lower() for text in texts)
    for row in rows:
        if row.get("interpretation_text"):
            assert row["interpretation_text"] in section
            assert any(row["interpretation_text"] in text for text in texts)
            assert row["template_key"] != "coef_continuous_association"
    if case in {"ordered", "threshold"}:
        assert "increase in 1/2" not in section and "increase in 2/3" not in section
        assert [r["variable"] for r in rows if r["parameter_role"] == "cut_point"] == ["1/2", "2/3"]
        assert section.lower().count("cut point") == 2
    if case == "probit":
        assert "1.6486" in section and "odds ratio" not in section.lower()
    if case == "poisson":
        assert "1.002546" in section and "1.2895" not in section
    if case == "log":
        assert "1.000003" in section and "0.0000 in visits" not in section
    if case in {"simple", "interaction", "switching"}:
        assert "increase in ATT" not in section and rows[0]["parameter_role"] == "aggregate"
    if case == "switching":
        assert "experimental" in section.lower()


def render(term, packet, columns, tmp_path):
    summary = diagnostic_example(model_results=[packet], normalized_x=columns, primary_type=packet["model_type"])
    view = build_report_view_model(summary, tmp_path)
    return next(row["text"] for row in view["coefficient_interpretations"] if row["variable"] == term)


def test_roles_cannot_be_guessed_from_names_or_an_interaction(tmp_path):
    packet = {"model_type": "ordinal_logit", "fit_policy_version": 5, "link": "probit",
              "outcome_levels": ["a", "b", "c"], "df_model": 2,
              "coefficients": {k: {"estimate": .1} for k in ["ATT", "1/2", "a/b", "b/c"]}}
    for slope in ("ATT", "1/2"):
        text = render(slope, packet, ["ATT", "1/2"], tmp_path)
        assert "probit index" in text.lower() and "cut point" not in text and "treatment" not in text
    assert "cut point" in render("a/b", packet, ["ATT", "1/2"], tmp_path).lower()
    mixed = {"model_type": "glm", "glm_family": "poisson", "fit_policy_version": 5,
             "coefficient_scale": "log_count", "coefficients": {k: {"estimate": .1} for k in ["size", "size:age"]}}
    assert "one-unit increase" not in render("size", mixed, ["size", "age"], tmp_path)


def test_a_nonlinear_category_is_a_contrast_without_an_invented_baseline(tmp_path):
    name = "C(Q('region'))[T.West]"
    packet = {"model_type": "probit", "fit_policy_version": 5, "coefficient_scale": "probit_index",
              "coefficients": {name: {"estimate": .03, "p_value": .01, "source_id": "source"}}}
    text = render(name, packet, ["region"], tmp_path)
    assert all(word in text.lower() for word in ("region", "west", "reference category", "probit index"))
    assert "one-unit" not in text and "(1)" not in text
    assert text in build_claims([packet], [], categorical_vars={"region"}, model_type="probit")[0]["claim"]


def test_unrecognized_scale_is_described_without_an_outcome_claim_and_old_runs_stay_fixed(tmp_path):
    cell = {"estimate": .17, "p_value": .045, "source_id": "source"}
    saved = {"model_type": "probit", "fit_policy_version": 4, "coefficients": {"z": cell}}
    with applying_fit_policy({"fit_policy_version": 4}):
        previous = render("z", saved, ["z"], tmp_path)
        assert "average change" in previous
    assert render("z", saved, ["z"], tmp_path) == previous
    other = {**saved, "fit_policy_version": 5, "model_type": "future_model"}
    text = render("z", other, ["z"], tmp_path)
    assert "coefficient" in text and "average change" not in text and "increase" not in text


def test_old_threshold_spacing_and_ordinal_link_remain_visible_to_all_readers(tmp_path):
    from workbench.agent.context_tools_support.summaries_results import _bounded_coefficient_row

    packet = {"model_type": "ordinal_logit", "model_id": "anything", "fit_policy_version": 5,
              "link": "probit", "method_version": 1, "outcome_levels": ["a", "b", "c"],
              "coefficients": {k: {"estimate": .13} for k in ["x", "a/b", "b/c"]}}
    summary = diagnostic_example(model_results=[packet], normalized_x=["x"], primary_type="ordinal_logit")
    assert "probit" in summary["model_identity"]["model_label"].lower()
    rows = [_bounded_coefficient_row(row) for row in summary["coefficients_summary"]["rows"]]
    assert [row["parameter_role"] for row in rows] == ["slope", "cut_point", "log_spacing"]
    assert rows[0]["coefficient_scale"] == "ordered_probit"
    assert "log distance" in render("b/c", packet, ["x"], tmp_path)


@pytest.mark.parametrize("case,field", [("poisson", "irr"), ("logit", "odds_ratio")])
def test_bounded_evidence_identifies_both_the_ratio_unit_and_the_coefficient(samples, case, field):
    from test_v192_results_ratios import estimate
    from workbench.agent.context_tools_support.summaries_results import _bounded_regression_table

    packet = estimate(case, samples["units_id"], "small")
    table = _bounded_regression_table([packet])
    cell = next(row for row in table["rows"] if row["term"] == "small")["models"]["unrelated"]
    assert cell["ratio_unit"] == 1 and cell["coefficient_scale"] == packet["coefficient_scale"]
    assert cell[field] != cell["estimate"] and cell[field+"_ci_lower"] <= cell[field] <= cell[field+"_ci_upper"]
    assert cell["ci_upper"] == packet["coefficients"]["small"]["ci_upper"]


def test_a_log_link_with_an_interaction_does_not_claim_an_unconditional_ratio(tmp_path):
    cell = {"estimate": 0.3, "source_id": "test"}
    packet = {"model_type": "poisson", "fit_policy_version": 5, "coefficient_scale": "log_count",
              "coefficients": {"a": cell, "a:b": cell}, "irr": {"a": {"irr": 1.3499, "ratio_unit": 1}}}
    text = render("a", packet, ["a", "b"], tmp_path)
    assert "jointly" in text and "1.3499" not in text


@pytest.mark.parametrize("case,role", [("threshold", "cut_point"), ("simple", "aggregate"), ("did", "treatment_contrast")])
def test_manual_run_detail_publishes_roles_without_editing_the_model(samples, tmp_path, case, role):
    from fastapi.testclient import TestClient
    from tests.test_report_export import app

    packet, summary, _ = read_run(tmp_path, samples, case)
    root, = tmp_path.glob("*/runs/" + summary["run_id"])
    source = root / "model_results" / f"{packet['model_id']}.json"
    before = source.read_bytes()
    response = TestClient(app).get(f"/runs/{root.name}", params={"project_root": str(root.parent.parent)})
    assert response.status_code == 200
    model = response.json()["model_results"][0]
    assert role in model["coefficient_roles"].values()
    if case == "threshold":
        assert model["coefficient_scale"] == "ordered_probit"
        assert model["model_label"] == "Ordinal probit regression"
    if case == "simple":
        assert "average treatment effect" in model["aggregate_label"].lower()
    assert source.read_bytes() == before


def test_a_text_predictor_expanded_by_the_formula_keeps_its_actual_contrast(samples):
    from test_v192_results_ratios import estimate

    frame = samples["flags"].assign(region=lambda data: data.binary.map({0: "East", 1: "West"}))
    result = estimate("probit", frame, "region")
    claim = build_claims([result], [])[0]["claim"]
    assert "region = West" in claim and "reference category" in claim
    assert "one-unit increase" not in claim


def test_display_rounding_cannot_turn_a_small_effect_and_its_standard_error_into_zero(samples, tmp_path):
    from workbench.agent.context_tools_support.summaries_results import _bounded_coefficient_row

    packet, summary, _ = read_run(tmp_path, samples, "log")
    saved = packet["coefficients"]["tiny"]
    assert 0 < saved["estimate"] < .00001 and 0 < saved["std_error"] < .00001
    for original in summary["coefficients_summary"]["rows"]:
        row = _bounded_coefficient_row(original)
        for field in ("estimate", "std_error", "ci_lower", "ci_upper", "p_value", "p_value_display"):
            assert row[field] == saved[field]
