import json
import pytest

from test_agent_report_tools import project as report_project, run
from test_numeric_grounding import _published_result, _tool
from workbench.agent.numeric_grounding import check
from workbench.agent.numeric_grounding_claims import C, U, V, checked_draft
from workbench.services.manual_report_text import agent_sample_size_error, report_sample_size_labels


def row(name, b, se, p):
    return dict(term=name, estimate=b, std_error=se, p_value=p, ci_lower=b-2*se, ci_upper=b+2*se)


first = row("distance", .178, .386, .645)
second = row("altitude", .716, .214, .001)
evidence = [_published_result("model.ols","model_result",{"coefficients":[first,second]})]


@pytest.mark.parametrize("sentence", [
    "p < 0.05", "p-value ≤ .05", "p is well below 0.05", "p 值远低于 0.01", "P＜5％",
    "The distance estimate is statistically significant (p < 0.05).",
    "The result is significant at the 5% level.", "distance 在 1% 的显著性水平下显著。",
    "distance 的 p 值不高于 0.05。", "p >= 0.65", "p > 0.645", "distance: p < 0.5",
    "distance is statistically significant.", "distance：p < 0.05，p = 0.645。",
])
def test_statistical_assertions_are_checked_before_threshold_and_number_exemptions(sentence):
    audit, reported, remains = checked_draft(sentence, [_tool({**first,"unrelated":.05})])
    assert audit.text == sentence and reported == remains and remains
    assert any(c.status in (C,U) and c.source for c in audit.claims)
    assert all(f.reason for f in remains if f.status)


@pytest.mark.parametrize("sentence", [
    "p > 0.05", "p ≤ 64.5%", "p >= .645", "p = 0.645", "distance 在 5% 水平下不显著。",
    "The result is not statistically significant at the 5% level.", "The test uses α = 0.05.",
    "Reject the null if p < 0.05.", "若 p < 0.05，则在 5% 水平下拒绝原假设。",
    "A p-value below 0.05 means statistical significance at that level.", "Significance: *** p < 0.01; ** p < 0.05; * p < 0.1",
])
def test_levels_rules_and_true_comparisons_stay_clean(sentence):
    assert not check(sentence, [_tool(first)])


@pytest.mark.parametrize("sentence", [
    "distance: 0.716 (SE 0.214, p = 0.001).",
    "distance: 0.716 (SE 0.214)", "distance: 0.716 (0.214)",
    "distance 的估计值为 0.716（标准误 0.214，p 值 0.001）。",
    "`distance`: .716 (SE .214, p = .001)", "distance: 0.716 (SE 0.386, p = 0.645).",
    "distance: 0.386 (SE 0.178, p = 0.645)", "distance = 0.386", "distance: 0.178 (SE 0.645)",
    "distance: −0.178 (SE 0.386)", "distance: 17.8 (SE 38.6)",
    "distance: 0.178 (SE 0.386, 95% CI [0.288, 1.144])",
    "distance: 0.178 (SE 0.386, p < 0.05).", "distance: p = 0.001",
    "distance and altitude both have p < 0.05.", "altitude 不显著（5% 水平）。",
    "distance: 0.178 (SE 0.386). altitude: 0.178 (SE 0.386).",
    "| Term | Estimate | SE | p |\n|---|---|---|---|\n| distance | 0.178 | 0.386 | <0.05 |",
])
def test_full_rows_pairs_and_singleton_labels_must_agree_with_the_named_term(sentence):
    assert check(sentence,evidence)


@pytest.mark.parametrize("sentence", [
    "distance: 0.178 (SE 0.386, p = 0.645).",
    "altitude: 0.716 (SE 0.214, p < 0.05).",
    "distance: 0.178 (SE 0.386, 95% CI [-0.594, 0.950])",
    "distance: 0.178 (SE 0.386). altitude: 0.716 (SE 0.214).",
    "distance: p > 0.05, altitude: p < 0.01",
    "altitude is significant at the 5% level, distance is not significant at the 5% level.",
    "distance: 17.8 percent (s.e. 38.6)", "altitude: 0.716 (SE 0.214, p=0.001)",
    "The 95% confidence interval for distance is [-0.594, 0.950].",
])
def test_supported_roles_can_be_stated_together(sentence):
    assert not check(sentence,evidence)


def test_compare_using_the_raw_p_and_the_as_written_operator_even_when_rounded():
    for raw in (.04999,.05,.05001):
        packet = [_tool({"term":"q", "p_value":raw, "estimate":.05})]
        assert not check("q: p = 0.05", packet)
        assert bool(check("q: p < 0.05", packet)) == (raw >= .05)
        assert bool(check("q: p ≤ 0.05", packet)) == (raw > .05)
        assert bool(check("q: p > 0.05", packet)) == (raw <= .05)
        assert bool(check("q: p ≥ 0.05", packet)) == (raw < .05)


@pytest.mark.parametrize("key", ["model_id", "run_id", "method"])
def test_the_provenance_is_part_of_the_key_and_fields_cannot_cross_fits(key):
    fits = [_tool({"models":[{key:name,"coefficients":[dict(values,term="q")]}
                              for name,values in zip(("fit_a","fit_b"),(first,second))]})]
    assert not check("fit_b q: 0.716 (SE 0.214, p < 0.01)",fits)
    assert check("fit_a q: 0.716 (SE 0.214, p < 0.01)",fits)
    assert check("q: 0.716 (SE 0.386, p = 0.645)",fits)
    assert any(f.status == U for f in check("q: p < 0.05",fits))
    assert not check("q: 0.716 (SE 0.214, p < 0.01)",fits)
    audit, _, wrong = checked_draft("fit_a q: p < 0.05", fits)
    assert wrong and any(c.status == C and "fit_a" in c.source for c in audit.claims)


def test_grouped_results_and_inline_interactions_keep_independent_identities():
    packet = [_tool({"coefficients":{"a":first | {"term":"a"}, "a:b":second | {"term":"a:b"}}})]
    assert not check("a:b: 0.716 (SE 0.214, p < 0.05)",packet)
    assert check("a: 0.716 (SE 0.214, p < 0.05)",packet)
    assert not check("a: 0.178 (SE 0.386); a:b: p < 0.05",packet)
    assert check("a:b: p > 0.1",packet)


def test_named_tests_and_adjusted_p_values_do_not_borrow_a_different_test():
    tools = [_tool({"tests":[{"test":"trend","p_value":.02, "p_value_corrected":.18},
                              {"test":"balance","p_value":.48}]})]
    assert not check("trend: p < 0.05",tools)
    assert check("trend: adjusted p < 0.05",tools)
    assert not check("trend: adjusted p > 0.05",tools)
    assert check("balance: p < 0.05",tools)
    assert check("trend: p < 5 percentage points", tools)


def test_anonymous_missing_and_withheld_inference_remain_unverified():
    for packet in [evidence, [_tool(dict(first,p_value=None))],
                   [dict(_tool(second),content=json.dumps({"ok":False,"output":second}))],
                   [{"role":"assistant","content":"p < 0.05"}]]:
        assert any(f.status == U for f in check("The result has p < 0.05.",packet))
    audit, _, findings = checked_draft("distance: p > 0.05",evidence)
    assert not findings and any(c.status == V and c.field=="distance" and c.source for c in audit.claims)


@pytest.mark.parametrize("line", ["每个参数约 15 个观测", "15 个观测值/参数", "15 observations per fitted parameter",
                                   "about 15 observations per parameter", "15 rows per estimated coefficient"])
def test_report_ratio_is_not_a_sample_size_and_nobs_cannot_supply_it(line):
    start=line.index("15")
    assert not report_sample_size_labels(line,start,start+2)
    assert agent_sample_size_error("",line,{},"r",{},require_model_id=False) is None
    assert check(line,[_tool({"nobs":15})])
    assert not check(line,[_tool({"summary":"15.0 rows per parameter."})])
    marker = line.replace("15","[[v:a]]")
    facts = {"a":{"field":"model/nobs","value":15,"source":{"run_id":"r","node_key":"model:m","result_ref":"model_results:m"}}}
    assert "ratio" in agent_sample_size_error("",marker,facts,"r",{"model:m":"rows"},require_model_id=False).lower()


def test_true_sample_sizes_do_not_disappear_beside_a_ratio():
    assert report_sample_size_labels("15 observations",0,2) == {"rows","sample"}
    for prose in ("15 observations per parameter. 60 observations", "每个参数 15 个观测，样本量为 60"):
        assert agent_sample_size_error("",prose,{},"r",{},require_model_id=False)

@pytest.mark.parametrize("sentence", ["q: 2.48 percentage points (SE 1.2)", "q：2.48 个百分点（标准误 1.2）"])
def test_scale_is_bound_to_the_quantity_and_its_error(sentence):
    p = [_tool(dict(row("q",.0248,.012,.039),unit="probability_difference"))]
    assert not check(sentence,p)
    assert check(sentence.replace("2.48","0.0248"),p)
    assert check(sentence.replace("percentage points","percent").replace("个百分点","%"),p)
    assert check(sentence,[_tool(dict(row("q",.0248,.012,.039),unit="relative_change"))])


def test_an_estimate_is_not_a_p_value_and_matching_values_are_not_enough():
    data = [_tool({"coefficients":[first,second],"elsewhere":.05,"nobs":60})]
    assert check("distance: p < .05",data)
    assert check("distance: p = 0.178",data)
    assert check("distance: p = 0.645 percentage points",data)
    assert check("altitude: p > 5 percent",data)
    assert not check("distance: p = 64.5 percent",data)
    assert not check("distance: p = 0.645 and altitude: p = 0.001",data)


def test_fractional_ratios_are_not_counts_or_arbitrary_numbers():
    given = [_tool({"rows_per_parameter":15.25,"nobs":61,"other":15.5})]
    assert not check("15.25 observations per parameter",given)
    assert check("15.5 observations per parameter",given)
    assert check("15.25 observations",given)
    assert check("61 rows per parameter",given)
    assert not check("61 observations",given)

def boundary_data(p):
    import numpy as np
    import pandas as pd
    from scipy.stats import t

    i = np.arange(96)
    x,z,e = [2*(i//k%2)-1 for k in (1,2,4)]
    b = t.isf(p/2, len(i)-3) / np.sqrt(len(i)-3)
    return pd.DataFrame(dict(x=x,z=z,y=1+x*b+z/2+e))


@pytest.mark.parametrize("nominal", [.0499998,.0500002,.0009998,.0010002,.0000003])
def test_public_evidence_retains_the_unrounded_p_before_comparing_thresholds(nominal):
    from workbench.contracts.model.result_versions import applying_fit_policy
    from workbench.econometrics.runner import run_ols
    from workbench.narrative.claims import _significance_text

    def fit():
        return run_ols(boundary_data(nominal),y="y",x=["x","z"],categorical_x=set(),covariance="unadjusted",
                       covariance_explicit=True,model_id="fit",robust=False)
    result, fitted=fit()
    p=float(fitted.pvalues.iloc[1])
    with applying_fit_policy({"fit_policy_version":5}):
        old,_ = fit()
    assert old["coefficients"]["x"]["p_value"] == round(p,6)
    public=result["coefficients"]["x"]["p_value"]
    assert public == p
    assert _significance_text(public) == _significance_text(p)
    assert abs(p-nominal)<1e-11
    assert bool(check("x: p < 0.05", [_tool(result)])) == (p>=.05)

def test_linear_and_event_reporting_use_the_test_value_before_formatting():
    from types import SimpleNamespace
    from scipy.stats import chi2
    import pandas as pd
    from workbench.contracts.model.result_versions import applying_fit_policy
    from workbench.econometrics.ols_contract import _normalize_linearmodels_result
    from workbench.engine.did_diagnostics import _att_from_fitted, _parallel_trends

    nominal = .0499998
    fitted = SimpleNamespace(nobs=100,params=pd.Series({"_did_D":2.0}),std_errors=pd.Series({"_did_D":1.0}),
                             pvalues=pd.Series({"_did_D":nominal}),
                             conf_int=lambda:pd.DataFrame({"lower":[.01],"upper":[3.99]},index=["_did_D"]))
    raw = {"pre_period_terms":["lead"],"pre_period_estimates":[chi2.isf(nominal,1)**.5],
           "pre_period_covariance":[[1.]]}

    def values():
        fit=_normalize_linearmodels_result(fitted,"m","test")
        return fit["coefficients"]["_did_D"]["p_value"], _att_from_fitted(fitted)["pvalue"], _parallel_trends(raw)["pvalue"]

    with applying_fit_policy({"fit_policy_version":5}):
        assert values()==(.05,.05,.05)
    assert values() == pytest.approx([nominal]*3,abs=1e-15,rel=0)
    assert _parallel_trends(raw)["verdict"]=="rejected"

@pytest.mark.parametrize("engine", ["", "v1","fast"])
@pytest.mark.parametrize("policy", [6, 7])
def test_fallback_replays_keep_requested_precision_and_the_reference_switch_is_exact(tmp_path,engine,policy,monkeypatch):
    monkeypatch.setattr("workbench.contracts.model.result_versions.CURRENT_FIT_POLICY", policy)
    from workbench.projects import create_project
    from workbench.orchestrator import run_workflow
    from test_v192_engine_versions import _rerun

    source = tmp_path/"clock.csv"
    boundary_data(.0499998).to_csv(source,index=False)
    project = create_project(tmp_path,"Threshold").root
    result=run_workflow(project,[source],mode="explicit",y="y",x=["x","z"],model_type="ols",
                        covariance="unadjusted",estimation_engine=engine)
    folder=project/"runs"/result["run_id"]
    path="model_results/ols_1.json"
    before=(folder/path).read_bytes()
    p=json.loads(before)["coefficients"]["x"]["p_value"]
    assert p == .05 if engine=="v1" else 0 < p < .05
    for step in range(2):
        folder=_rerun(folder,{})
        assert before==(folder/path).read_bytes()
    copied=_rerun(folder,{"covariance":"unadjusted"})
    assert (copied/path).read_bytes()==before
    selected=_rerun(copied,{"numerical_engine_version":"v1"})
    assert json.loads((selected/path).read_bytes())["coefficients"]["x"]["p_value"]==.05
    changed=_rerun(folder,{"covariance":"robust"})
    revised=json.loads((changed/path).read_bytes())
    assert (revised.get("fit_policy_version")==policy)==(engine!="v1")
    assert "unadjusted" not in revised.get("estimation_engine_versions",{}).get("engine_fallback_reason","")
    assert (_rerun(changed,{})/path).read_bytes()==(changed/path).read_bytes()

@pytest.mark.parametrize("wrong", [
    "distance: p=0.645, statistically significant", "distance is significant (p = 0.645).",
    "distance 的结果有统计学意义（p = 0.645）。", "distance 有统计学显著性。",
    "Distance: 0.716 (SE 0.214)", "distance 的结果不具有统计学意义，但 altitude 没有统计学意义。",
])
def test_a_true_number_does_not_validate_the_wrong_conclusion(wrong):
    assert check(wrong,evidence)


@pytest.mark.parametrize("valid", [
    "p < 0.05 is the significance criterion.",
    "distance: 0.178 (SE 0.386, p > .05), altitude: 0.716 (SE 0.214, p < .05)",
    "distance p > .05 while altitude p < .05", "distance is not significant", "distance 的系数不显著。",
    "The altitude coefficient is statistically significant.", "altitude 的系数显著",
    "distance 的结果不具有统计学意义，但 altitude 有统计学意义。",
])
def test_each_conclusion_uses_its_own_term_and_the_stated_level(valid):
    assert not check(valid,evidence)


def test_levels_and_source_receipts_cannot_leak_between_clauses():
    pair = [_tool({"models":[{"model_id":key,"coefficients":[dict(values,term="q")]}
                              for key,values in zip(("north","south"),(first,second))]})]
    good = "north q: 0.178 (p > 0.05), south q: 0.716 (p < 0.05)."
    assert not check(good,pair)
    assert check(good.replace("north","south"),pair)
    data = [_tool(dict(first,p_value=.08))]
    assert any(f.status==U for f in check("distance is significant",data))
    assert not check("distance is significant at 10% but not significant at 5%",data)


def test_old_coefficient_readers_do_not_invent_precision_at_the_boundary():
    from workbench.agent.context_tools_support.coefficients import _public_requested_model_coefficients

    for raw in (.05,0.):
        fit = {"schema_version":1, "model_id":"saved", "engine":"statsmodels",
               "coefficients":{"x":row("x",.12,.03,raw)}}
        source = _public_requested_model_coefficients(run_id="old",result=fit,requested_terms=("x",))
        data = [_tool(source)]
        assert source["coefficients"][0]["p_value"]==raw
        assert not check("x: p < 0.10",data)
        assert any(f.status==U for f in check("x: p >= 0.05" if raw else "x: p = 0",data))

def test_group_predicates_are_checked_against_every_named_result():
    for sentence in ("altitude: 0.716, distance is not significant, both p values are above 0.4.",
                     "altitude 的系数为 0.716，distance 不显著，p 值都大于 0.4。"):
        assert check(sentence,evidence)
    assert not check("distance p > .05, altitude p < .05, distance p > .1",evidence)

@pytest.mark.parametrize("sentence", [
    "distance: 0.178 (p = 1)", "altitude: p = 0", "altitude: 0.716 (SE 0.214, p = 0.0)",
    "absent: 0.178 (SE 0.386)", "missing_name: 0.716 (SE 0.214, p=0.001)", "distance: 0.178***",
])
def test_probability_bounds_significance_marks_and_row_labels_must_be_supported(sentence):
    assert check(sentence,evidence)
    assert not check("altitude: 0.716***",evidence)
    assert not check("**distance: 0.178**",evidence)

def test_saving_a_report_identifies_the_conflict_without_losing_the_last_version(report_project):
    from workbench.agent.report_tools import report_save_tool, ToolVisibleError
    from workbench.agent.session import JsonlSessionRepository

    report_project.select({f"coefficient/distance/{k}": v for k, v in first.items() if k != "term"})
    JsonlSessionRepository(report_project.root/"workbench").append("s","message",_tool(first))
    save=report_save_tool(report_project.root,session_id="s")
    args=dict(run_id="run_1",title="Test",text="distance: p > 0.05")
    run(save,args)
    with pytest.raises(ToolVisibleError,match="REPORT_NUMBER_UNVERIFIED.*distance.*0.645"):
        run(save,dict(args,text="distance: p < 0.05"))
    assert [r["text"] for r in report_project.saved]==[args["text"]]


def test_representable_tails_do_not_disappear_in_the_last_subtraction():
    from pathlib import Path
    import pandas as pd
    from scipy import stats
    from workbench.econometrics.runner import run_iv_2sls

    frame=pd.read_csv(Path(__file__).parent/"fixtures/admission/iv_2sls/data.csv")
    model,fit=run_iv_2sls(frame,"y",["x1"],["xe"],["z"],"iv")
    for term,row in model["coefficients"].items():
        assert row["p_value"]==2*stats.norm.sf(abs(fit.tstats[term]))>0
    assert check("x1: p < 1e-30",[_tool(model)])
    assert not check("x1: p < 1e-20",[_tool(model)])

@pytest.mark.parametrize("covariance",["robust","unadjusted","clustered"])
def test_panel_tails_keep_their_inference_degrees_of_freedom(covariance):
    from pathlib import Path
    import pandas as pd
    from scipy import stats
    from workbench.econometrics.runner import run_panel_ols

    data=pd.read_csv(Path(__file__).parent/"fixtures/admission/panel_ols/data.csv")
    model,fit=run_panel_ols(data,"y",["x1"],"g","time","fe",covariance=covariance)
    df=data.g.nunique()-1 if covariance=="clustered" else fit.df_resid
    assert model["coefficients"]["x1"]["p_value"]==2*stats.t.sf(abs(fit.tstats["x1"]),df)>0

@pytest.mark.parametrize("name",["a × b","`a * b`","a·b","a*b","`a` × `b`","a:b"])
def test_only_the_declared_product_owns_its_effect_and_test(name):
    packet=[_tool({"coefficients":[dict(first,term=k) for k in ("a","b")]+[dict(second,term="a:b")]})]
    for phrase in ("0.716 (SE 0.214, p < 0.05)", "p < 0.05", "0.716"):
        text=f"{name}: {phrase}"
        audit,_,errors=checked_draft(text,packet)
        assert not errors and any(c.field=="a:b" and c.status==V for c in audit.claims)
        assert all(text[c.start:c.end]==c.observed for c in audit.claims)
    for phrase in ("0.178 (SE 0.386, p = 0.645)","0.716 (SE 0.386)","p > 0.05","0.178"):
        assert check(f"{name}: {phrase}",packet)

@pytest.mark.parametrize("heading,out,inside",[
    ("The standard error of q","Without","With"),("q 的标准误","不含","含")])
def test_model_labels_constrain_the_owning_fit_even_if_only_one_coefficient_was_requested(heading,out,inside):
    fits=[dict(run_id=key,predictors=xs,coefficients=[dict(row,term="q")])
          for key,xs,row in [("short",["q"],first),("long",["q","z"],second)]]
    body=f"{heading}:\n- {out} `z`: 0.386\n- {inside} `z`: 0.214"
    reports=[_tool({"models":fits})]
    audit,_,issues=checked_draft(body,reports)
    assert not issues and [c.status for c in audit.claims]==[V,V]
    for a,b in [("386","214"),("214","386")]:
        assert check(body.replace(a,b),reports)
    fits[0]["predictors_omitted"]=1
    assert any(f.status==U for f in check(body,[_tool({"models":fits})]))

def test_truncation_only_obscures_membership_of_terms_not_shown():
    packet=[_tool({"predictors":["q","z"],"predictors_omitted":2,"coefficients":[dict(first,term="q")]})]
    header="Standard error of q:\n"
    assert check(header+"- Without z: 0.386",packet)
    assert not check(header+"- With z: 0.386",packet)
    assert any(f.status==U for f in check(header+"- Without w: 0.386",packet))
    assert not check(header+"- With z: 0.386\n\nOther results\n- Without z: 0.178",packet)

def test_zero_does_not_certify_a_subnormal_bound_or_exact_zero():
    data=[_tool({"term":"q","p_value":0.0})]
    for phrase in ("p ≤ 0","p < 1e-320","p > 0"):
        assert any(f.status==U for f in check("q: "+phrase,data))
    assert not check("q: p < 0.05",data)



@pytest.mark.parametrize("changes", [{}, {"x":["x1"]}, {"model_options":{"covariance":"unadjusted"}}])
def test_completed_fit_and_its_separate_replay_evidence_must_both_match(tmp_path,changes):
    import test_rerun_service as r
    from workbench.contracts.model.result_versions import VERSIONS_KEY

    root = r.create_project(tmp_path,"receipt").root
    source = r._create_terminal_run(root)
    node = r._model_node(root,source)
    ctx = r._workbench_context(root,source,node)
    service = r.RerunService(root)
    child = service.submit(r.RerunSubmissionRequest(source,node,changes,workbench_context=ctx)).run_id
    assert r._wait_terminal(root,child) == "completed"
    request = r.RerunReconciliationRequest(source,child,node,changes,ctx)
    assert service.reconcile_submission(request).status == "completed"
    path = root/"runs"/child/"run_inputs.json"
    raw = path.read_bytes()
    for name in ("rerun_inputs",VERSIONS_KEY,"contract_metadata"):
        record = json.loads(raw)
        assert record["rerun_inputs"]["source_fit_versions"] == record[VERSIONS_KEY][node.removeprefix("model:")]
        record[name].clear()
        path.write_text(json.dumps(record))
        assert service.reconcile_submission(request).status == "failed", name
    path.write_bytes(raw)
    assert service.reconcile_submission(request).verification["passed"]


def test_reselecting_a_family_binds_the_owning_method_then_replays_it(tmp_path):
    from test_measurement_level_v187 import _survey_frame
    from test_v192_engine_versions import _rerun
    from workbench.projects import create_project
    from workbench.orchestrator import run_workflow

    source = tmp_path/"items.csv"
    _survey_frame().to_csv(source,index=False)
    root = create_project(tmp_path,"scale").root
    first = run_workflow(root,[source],mode="auto",model_type="auto",y="q1",x=["x"])
    child = _rerun(root/"runs"/first["run_id"], {"labels":{"measurement_level":{"q1":"ordinal"}}})
    file = "model_results/ordinal_logit_1.json"
    saved = (child/file).read_bytes()
    receipt = json.loads(saved)["estimation_engine_versions"]
    assert receipt["method_version"] == 2 and "poisson" not in receipt.get("engine_fallback_reason","")
    assert (_rerun(child,{})/file).read_bytes() == saved
