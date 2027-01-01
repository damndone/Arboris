from contextlib import closing
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pypdf import PdfReader

from consistency_cases import design_fit, survey_data
from workbench.app import app
from workbench.contracts.model import result_versions
from workbench.exports import export_pdf
from workbench.report_view_model import build_regression_table


@pytest.mark.parametrize("slope,expected", [
    (0, .95133962090247348), (.2, .40112737231246942), (.4, .11061462464841146),
    (.6, .02966657041112479), (.8, .00892118523896265), (1.2, .00121701127056259),
])
def test_probability_labels_follow_the_final_design_estimate(tmp_path, slope, expected):
    _, model = design_fit(tmp_path, survey_data(slope))
    row = model["coefficients"]["x"]
    assert row["p_value"] == pytest.approx(expected, abs=1e-12)
    assert not row.get("p_value_display"), "Remove the ordinary-fit threshold before reporting design inference"
    assert "display_estimate" not in row
    assert model["fit_policy_version"] == 7
    assert model["coefficients"]["Intercept"]["p_value_display"] == "< 0.001"


def test_saved_table_excel_and_rendered_pdf_agree_on_the_same_slope(tmp_path):
    run, fit = design_fit(tmp_path, survey_data(.2))
    table = build_regression_table([("ols_1", fit)])
    pdf = export_pdf({"title": "Survey", "regression_table": table}, run,
                     filename="survey.pdf", artifact_id="survey_pdf")
    text = " ".join(" ".join(p.extract_text().split()) for p in PdfReader(pdf).pages)
    assert "p 0.40113" in text and text.count("p < 0.001") == 1
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post(f"/runs/{run.name}/report/result-table-export",
                               params={"project_root": str(run.parent.parent)},
                               json={"sections": ["coefficients", "regression_table"]})
        assert response.status_code == 200
        with closing(load_workbook(BytesIO(response.content), read_only=True)) as book:
            columns, *rows = book["regression_table"].values
            entry = dict(zip(columns, next(row for row in rows if row[0] == "x")))
            assert entry["ols_1 p_value"] == pytest.approx(.40112737231246942, abs=1e-12)
            assert not entry.get("ols_1 p_value_display")


def test_prior_design_policy_keeps_its_original_display(tmp_path, monkeypatch):
    monkeypatch.setattr(result_versions, "CURRENT_FIT_POLICY", 6)
    _, model = design_fit(tmp_path, survey_data(.2))
    assert model["coefficients"]["x"]["p_value_display"] == "< 0.001"
    assert model["fit_policy_version"] == 6


def test_preliminary_scientific_notation_does_not_survive_a_change_in_inference(tmp_path):
    data = survey_data(.2)
    data["x"] *= 10_000
    _, fit = design_fit(tmp_path, data)
    slope = fit["coefficients"]["x"]
    assert slope["estimate"] == pytest.approx(.186842105263158 / 10_000, abs=1e-14)
    assert "display_estimate" not in slope
    assert not slope.get("p_value_display")


@pytest.mark.parametrize("damage", [
    "missing", "alias", "wrong_method", "other_covariance", "no_terms",
    "missing_policy", "downgraded_policy", "missing_evidence", "missing_methods", "missing_both",
    "wrong_interval_method", "wrong_distribution", "wrong_alpha", "missing_level", "wrong_df_method",
    "missing_df", "disagreeing_config", "wrong_use_t", "stripped", "wrong_owner", "invalid_evidence",
    {"estimate": "0.1"}, {"estimate": float("nan")}, {"estimate": None}, {"std_error": None},
    {"std_error": True}, {"ci_upper": None}, {"ci_lower": None, "ci_upper": None},
    {"ci_lower": -1.5, "ci_upper": 1.75}, {"p_value_display": 123},
    {"estimate": -.1868}, {"std_error": .01}, {"std_error": -.01},
    {"p_value_display": "< 0.001"}, {"display_estimate": "9.75e-11"},
    {"p_value": -.001}, {"p_value": 0.}, {"p_value": .004}, {"p_value": .45},
    {"ci_lower": 2.}, {"ci_lower": .03, "ci_upper": .17},
    {"ci_lower": .01, "ci_upper": .25}, {"log_p_value": -824.}, {"p_value": None},
])
def test_stop_inconsistent_inference_before_any_result_is_published(tmp_path, monkeypatch, damage):
    import json
    from workbench.engine.stages import estimation
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    prepare = estimation._with_date_units

    def inject(result, dates):
        current = prepare(result, dates)
        if damage == "missing":
            current["coefficients"].pop("x")
        elif damage == "alias":
            current["coefficients"]["other"] = current["coefficients"].pop("x")
        elif damage == "no_terms":
            current.pop("coefficients")
        elif damage == "wrong_method":
            current["covariance_evidence"]["p_value_method"] = "unknown"
        elif damage in ("missing_policy", "downgraded_policy", "missing_evidence", "missing_methods", "missing_both"):
            if damage == "missing_policy":
                current.pop("fit_policy_version")
            elif damage == "downgraded_policy":
                current["fit_policy_version"] = 6
            elif damage == "missing_methods":
                for key in ("confidence_interval_method","p_value_method"):
                    current["covariance_evidence"].pop(key)
            else:
                current.pop("covariance_evidence")
                if damage == "missing_both":
                    current.pop("inference_config")
            current["coefficients"]["x"]["p_value"] = .004
        elif damage == "stripped":
            for field in ("inference_config", "inference_config_fingerprint", "covariance_evidence", "fit_policy_version"):
                current.pop(field)
            current["coefficients"]["x"]["p_value"] = .004
        elif damage == "wrong_owner":
            current["model_id"] = "other"
        elif damage == "invalid_evidence":
            current["covariance_evidence"] = "t"
        elif damage == "disagreeing_config":
            current["inference_config"] = dict(current["inference_config"], effective_df=1)
        elif isinstance(damage, str) and damage in {"wrong_interval_method", "wrong_distribution", "wrong_alpha",
                                                    "missing_level", "missing_df", "wrong_df_method", "wrong_use_t"}:
            key, value = {
                "wrong_interval_method": ("confidence_interval_method", "normal_z"),
                "wrong_distribution": ("inference_distribution", "normal"),
                "wrong_alpha": ("alpha", .1), "missing_level": ("confidence_level", None),
                "missing_df": ("effective_df", None), "wrong_df_method": ("df_method", "residual"),
                "wrong_use_t": ("use_t", False),
            }[damage]
            if value is None:
                current["covariance_evidence"].pop(key)
            else:
                current["covariance_evidence"][key] = value
        elif damage == "other_covariance":
            current["covariance_estimator"] = "ordinary"
        else:
            current["coefficients"]["x"].update(damage)
        return current

    monkeypatch.setattr(estimation, "_with_date_units", inject)
    src = tmp_path/"survey.csv"
    survey_data(.2).to_csv(src, index=False)
    root = create_project(tmp_path, "Synthetic").root
    response = run_workflow(root, [src], mode="auto", model_type="ols", x=["x"], y="y",
                            sampling_weight="wt", survey_strata_col="stratum", survey_psu_col="psu")
    run = root/"runs"/response["run_id"]
    assert response["status"] == "failed", "Refuse contradictory estimates or inference before marking the model complete"
    issues = json.loads((run/"errors.json").read_bytes())["issues"]
    finding = next(issue for issue in issues if issue["code"] == "INCONSISTENT_INFERENCE")
    assert finding["severity"] == "BLOCKER"
    assert "x" in finding["message"] and "refit" in finding["message"].lower()
    assert not (run/"model_results/ols_1.json").exists()
    assert not (run/"model_results/inference_kernels/ols_1.json").exists()
    assert not (run/"reports/report.html").exists()


@pytest.mark.parametrize("n,expected", [
    (40, (.03752345215759850, .002335766044115145, 1.57280067204108e-18, -.000111843961763247, .00396970884631385)),
    (64, (.02344322344322344, .00112102247742507, 8.8315905667048e-30, -.0000408424703339979, .00234785478216996)),
    (107, (.01401869158878504, .000508902144187895, 7.374942430045e-50, -.0000139776429298362, .001354147661500985)),
])
@pytest.mark.parametrize("mode", ["auto", "explicit"])
def test_postestimation_preserves_the_reported_covariance_after_model_selection(tmp_path, n, expected, mode):
    model, kernel, contrast = _separated_fit(tmp_path, n, mode)
    assert model["covariance_estimator"] == kernel["covariance_estimator"] == "HC3"
    assert kernel["param_names"] == ["Intercept", "x"]
    row = model["coefficients"]["x"]
    assert (row["estimate"], row["std_error"], row["p_value"], kernel["vcov"][0][1], kernel["vcov"][0][0]) == pytest.approx(
        expected, rel=1e-12, abs=0)
    for key in ("estimate", "std_error", "p_value"):
        assert contrast[key] == row[key], "Use the covariance fit for contrasts and the plain fit for diagnostics"


def test_policy_six_preserves_the_original_automatic_fallback_kernel(tmp_path, monkeypatch):
    monkeypatch.setattr(result_versions, "CURRENT_FIT_POLICY", 6)
    model, kernel, contrast = _separated_fit(tmp_path, 40, "auto")
    assert model["coefficients"]["x"]["std_error"] == .0023357660441151416
    assert kernel["covariance_estimator"] == "nonrobust"
    assert contrast["std_error"] == .003509997548568425


def _separated_fit(tmp_path, n, mode):
    import json
    from workbench.postestimation.core import lincom
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    source = tmp_path/"separated.csv"
    source.write_text("y,x\n" + "".join(f"{int(i > n//2)},{i}\n" for i in range(1, n + 1)))
    project = create_project(tmp_path, "Threshold")
    result = run_workflow(project.root, [source], mode=mode, y="y", x=["x"],
                          model_type="auto" if mode == "auto" else "ols")
    run = project.root/"runs"/result["run_id"]
    assert result["status"] == "completed", (run/"errors.json").read_text()[:500]
    model = json.loads((run/"model_results/ols_1.json").read_bytes())
    kernel = json.loads((run/"model_results/inference_kernels/ols_1.json").read_bytes())
    return model, kernel, lincom(kernel, {"x": 1})
