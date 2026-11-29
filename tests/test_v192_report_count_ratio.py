"""The hand-written research draft uses the retained count model's own intervals."""
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from workbench.http.manual_report_routes import router
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.report_view_model import build_regression_table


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
    # Without the matching graph design, ratios must not be assigned to a
    # one-unit additive change. Keep the evidence-bound coefficient summary.
    unmatched = [f for f in draft["facts"] if f["source"]["result_ref"] != "graph.json"]
    generic = research_draft(unmatched, [], [])
    assert "one-unit increase" not in generic and "IRR and 95% CI" not in generic


def test_count_interval_rounded_to_one_has_no_direction_claim():
    import math
    from hashlib import sha256
    from workbench.report_research import research_draft
    from workbench.services.manual_report_text import render_values

    for lower, upper in ((.998, .99996), (1.00004, 1.002), (1.0004, 1.002)):
        # First two lose the distinction in the saved four-decimal IRR.
        # The third loses it in the final four-significant-digit display.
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
