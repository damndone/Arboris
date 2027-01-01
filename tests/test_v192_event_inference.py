import json

import numpy as np
import pytest

from test_v192_decomposition import staggered, run_workflow, create_project, normalize_did_input
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.econometrics.runner import run_cs_did, run_sa_did
from workbench.services.effect_evidence import effect_diagnostics


def panel(noise=0, scale=1, offset=0):
    frame = staggered("exact")
    if noise:
        frame["y"] = frame.y + noise*np.random.default_rng(931).normal(size=len(frame))
    frame["y"] = frame.y*scale+offset
    return frame


def estimate(data, method, *, cluster=None, honest=False, base="varying"):
    norm = normalize_did_input(data, mode="cohort", entity="id", time="year", y="y", cohort="cohort")
    args = dict(cluster_var=cluster, B=100, method_version=2, honest_did=honest)
    if method == "interactions":
        return run_sa_did(norm, **args)
    return run_cs_did(norm, control_group="never", est_method=method, covariates=[], anticipation=0,
                      base_period=base, **args)


def no_intervals(report):
    assert report["metadata"]["inference_status"] == "unavailable"
    assert any("inference" in w.lower() and "y" in w and "check" in w.lower() for w in report["warnings"])
    assert report["att_gt"] and all(row["se"] is None for row in report["att_gt"])
    for item in report["aggregations"].values():
        assert item["overall_se"] is None
        assert item.get("overall_pointwise_ci") is None and item.get("overall_uniform_band") is None
        assert item["se"] == [None]*len(item["estimate"])
        for field in ("pointwise_ci", "uniform_band"):
            assert not any(item.get(field, [])) and item.get("uniform_crit") is None
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("method", ["interactions", "dr", "reg", "ipw"])
@pytest.mark.parametrize("offset", [0, 2**55, -2**55])
def test_exact_treatment_effects_are_identified_but_have_no_residual_inference(method, offset):
    data = panel(offset=offset).sample(frac=1, random_state=4)
    data["region"] = data.id % 7
    report = estimate(data, method, cluster="region", base="universal")
    assert report["aggregations"]["simple"]["overall"] == pytest.approx(2, abs=1e-13)
    no_intervals(report)


@pytest.mark.parametrize("noise,scale", [(1e-9, 1.), (1., 1e-12), (1e-5, 1e6), (1., 1.)])
@pytest.mark.parametrize("method", ["interactions", "dr", "reg", "ipw"])
def test_small_genuine_variation_is_not_judged_by_the_size_of_a_standard_error(noise, scale, method):
    agg = estimate(panel(noise, scale), method)["aggregations"]["simple"]
    assert 0 < agg["overall_se"] < scale*noise
    low, high = agg["overall_pointwise_ci"]
    assert low < agg["overall"] < high


@pytest.mark.parametrize("scale", [1., 1e-12, 1e6])
def test_perfect_saturation_on_a_ragged_panel_with_different_cohort_effects(scale):
    data = panel()
    data.loc[data.cohort == 2003, "y"] += data.d[data.cohort == 2003]
    data["y"] = data.y * scale
    report = estimate(data.drop([9, 42, 193]), "interactions")
    assert report["aggregations"]["simple"]["overall"]/scale == pytest.approx(2.6, abs=1e-11)
    no_intervals(report)


def test_group_time_aggregation_preserves_real_uncertainty_from_unequal_cohort_effects():
    df = panel()
    df["y"] += (df.cohort == 2003)*df.d
    result = estimate(df, "dr")
    assert all(cell["se"] is None for cell in result["att_gt"])
    simple = result["aggregations"]["simple"]
    assert simple["overall"] == pytest.approx(2.6)
    assert simple["overall_se"] == pytest.approx(np.sqrt(.01152), abs=1e-13)
    dynamic = result["aggregations"]["dynamic"]
    for event, se, limits in zip(dynamic["event_time"], dynamic["se"], dynamic["pointwise_ci"], strict=True):
        if 0 <= event < 4:
            assert se > 0 and limits[0] < 2.5 < limits[1]
        else:
            assert se is None and limits is None


@pytest.mark.parametrize("method", ["interactions", "dr"])
def test_prior_sampling_uncertainty_is_unchanged_under_its_saved_rule(method):
    with applying_fit_policy({"fit_policy_version": 5}):
        earlier = estimate(panel().astype({"y": float}), method, base="varying")
    old = earlier["aggregations"]["simple"]
    assert old["overall_se"] > 0 and old["overall_pointwise_ci"] is not None
    current = estimate(panel().astype({"y": float}), method)
    assert current["aggregations"]["simple"]["overall"] == old["overall"]
    no_intervals(current)


def workflow(tmp_path, family, honest=False):
    tmp_path.mkdir(exist_ok=True)
    p = tmp_path / "input.csv"
    panel().to_csv(p, index=False)
    root = create_project(tmp_path, "exact").root
    out = run_workflow(root, [p], mode="explicit", model_type=family, y="y", x=[], entity_col="id",
                       time_col="year", did_mode="cohort", did_cohort_col="cohort", honest_did=honest)
    folder = root / "runs" / out["run_id"]
    assert out["status"] == "completed", (folder/"errors.json").read_text()
    return folder


@pytest.mark.parametrize("family", ["cs_did", "sa_did"])
@pytest.mark.parametrize("honest", [False, True])
def test_suppression_reaches_the_saved_kernel_chart_report_and_sensitivity(tmp_path, family, honest):
    run = workflow(tmp_path, family, honest)
    model = json.loads((run / f"model_results/{family}_1.json").read_bytes())
    doc = json.loads((run / f"{family}.json").read_bytes())
    att = model["coefficients"]["ATT"]
    assert att["estimate"] == pytest.approx(2, abs=1e-13)
    assert all(att.get(key) is None for key in ("std_error", "p_value", "ci_lower", "ci_upper"))
    no_intervals(doc)
    kernel = json.loads((run / f"model_results/inference_kernels/{family}_1.json").read_bytes())
    assert kernel["vcov_scope"] == "unavailable" and kernel["vcov"] is None
    assert not kernel["interfaces"] and not kernel["params"]
    assert set(kernel["unavailable"].values()) == {doc["metadata"]["inference_notice"]}
    assert effect_diagnostics(doc, model)["diagnostics"]["group_time"]["pre_periods"] == 0
    assert effect_diagnostics(doc, {**model, "fit_policy_version": 5}) is None
    assert effect_diagnostics(doc, {**model, "warnings": []}) is None
    assert effect_diagnostics(doc, {**model, "coefficients": {"ATT": {**att, "std_error": 1}}}) is None
    plan = json.loads((run / "figures/plan.json").read_bytes())
    series = plan["options"]["did_event_study"]
    assert series["estimate"] and not any(series.get("uniform_band", []))
    report = (run/"reports/report.html").read_text()
    assert "inference unavailable" in report.lower()
    if honest:
        for track in doc["honest_did"].values():
            assert track["status"] == "not_available" and "inference" in track["reason"].lower()


@pytest.mark.parametrize("method", ["interactions", "dr", "ipw", "reg"])
@pytest.mark.parametrize("scale", [1e-12, 1., 1e6])
def test_no_effect_and_no_residuals_are_also_exact(method, scale):
    data = panel()
    data["y"] = (data.y - 2*data.d) * scale
    result = estimate(data, method)
    no_intervals(result)


def test_large_unit_effects_cannot_hide_real_changes_in_other_units():
    data = panel()
    data.loc[data.id == 0, "y"] += 2**51
    data["y"] = data.y.astype(float)
    data.loc[data.id == 1, "y"] += (data.year % 2)*.01
    translated = estimate(data, "interactions")
    data.loc[data.id == 0, "y"] -= 2**51
    reference = estimate(data, "interactions")
    for key in ("overall", "overall_se"):
        assert translated["aggregations"]["simple"][key] == pytest.approx(
            reference["aggregations"]["simple"][key], abs=1e-12)


@pytest.mark.parametrize("family", ["cs_did", "sa_did"])
def test_completed_script_snapshot_keeps_effect_and_rejects_unverified_omissions(tmp_path, family):
    from workbench.contracts.model.script_results import aggregate_completed_document
    from workbench.script_export.builder import build_script_plan

    run = workflow(tmp_path, family)
    documents = {
        "evidence": json.loads((run / f"{family}.json").read_bytes()),
        "kernel": json.loads((run / f"model_results/inference_kernels/{family}_1.json").read_bytes()),
    }
    model = json.loads((run / f"model_results/{family}_1.json").read_bytes())
    receipt = build_script_plan(run.parent.parent, run.name, f"model:{family}_1")
    expected = receipt.plan.steps[-1].expected
    assert not expected["std_errors"]
    assert any("overall" in k and v["value"] == model["coefficients"]["ATT"]["estimate"]
               for k, v in expected["statistics"].items())
    aggregate_completed_document(model, documents)
    for change in ({"fit_policy_version": 5}, {"warnings": []}):
        with pytest.raises(ValueError):
            aggregate_completed_document({**model, **change}, documents)
    for change in ({"vcov": [[0]]}, {"unavailable": {}}):
        with pytest.raises(ValueError):
            aggregate_completed_document(model, {**documents, "kernel": {**documents["kernel"], **change}})


@pytest.mark.parametrize("scale", [1e-180, 1e180])
@pytest.mark.parametrize("method", ["interactions", "dr"])
def test_unrepresentable_variance_is_neither_a_perfect_fit_nor_an_infinite_interval(method, scale):
    with pytest.raises(ValueError, match=r"variance.*y.*[Rr]escale"):
        estimate(panel(noise=1, scale=scale), method)
