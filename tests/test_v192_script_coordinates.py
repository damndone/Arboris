"""Check exported models in each actual program, including the off-diagonal covariance."""
from dataclasses import replace
import json

import numpy as np
import pandas as pd
import pytest

from consistency_cases import analysis
from test_script_export_data_oracles import execute, fresh_directory
from workbench.script_export.plan import LANGUAGES, ScriptExportRefusal, ScriptPlan
from workbench.script_export.render import export_script
from workbench.services.script_export import _prepare


def source_values(shift, offset, scale):
    day = np.arange(1, 61)
    return pd.DataFrame(dict(distance=shift+scale*day, outcome=offset+5+2*day+((day-1)%3-1)*.3))


def independent_hc3(values, offset, shift, scale):
    valid = values.dropna()
    x = np.column_stack((np.ones(len(valid)), (valid.distance.to_numpy()-shift)/scale))
    y = valid.outcome.to_numpy()-offset
    q, r = np.linalg.qr(x)
    b = np.linalg.solve(r, q.T@y)
    errors = (y-x@b)/(1-np.sum(q*q, axis=1))
    scores = np.linalg.solve(r, q.T)*errors
    transform = np.array([[1., -shift/scale], [0., 1/scale]])
    beta = transform@b + [offset, 0.]
    cov = transform@scores@scores.T@transform.T
    return np.r_[beta, np.sqrt(np.diag(cov)), cov.ravel()]


def capture(key, language):
    if language == "python":
        return f"""
record = results[{key!r}]
order = [record['names'].index(label) for label in ('Intercept', 'distance')]
values = [record[k][label] for k in ('beta', 'se') for label in ('Intercept', 'distance')]
np.savetxt("original.tsv", np.r_[values, record['covariance'][np.ix_(order,order)].ravel()], fmt="%.17g")
"""
    if language == "r":
        return f"""
record <- results[["{key}"]]
labels <- c("Intercept","distance")
idx <- match(labels,record$names)
values <- c(record$beta[labels],record$se[labels],record$covariance[idx,idx])
writeLines(sprintf("%.17g",values),"original.tsv")
"""
    return """
matrix C = e(V)
local i = colnumb(C,"_cons")
local j = colnumb(C,"distance")
file open report using "original.tsv", write text
file write report %24.17g (_b[_cons]) _n %24.17g (_b[distance]) _n
file write report %24.17g (_se[_cons]) _n %24.17g (_se[distance]) _n
file write report %24.17g (C[`i',`i']) _n %24.17g (C[`i',`j']) _n
file write report %24.17g (C[`j',`i']) _n %24.17g (C[`j',`j']) _n
file close report
"""


def bundle(run, language, key="model:ols_1"):
    files, info, _ = _prepare(run.parent.parent,run.name,key,language,True)
    plan = ScriptPlan.from_dict(json.loads(files["plan.json"]))
    script = export_script(plan, language, require_native=True)
    assert info["fully_native"] and script.fully_native
    assert files[script.filename] == script.text.encode()
    directory = fresh_directory()
    for name, raw in files.items():
        if name != script.filename:
            (directory / name).write_bytes(raw)
    return directory, plan, script


def replay(run, language, expected):
    directory, plan, script = bundle(run, language)
    step = plan.steps[-1]
    assert not step.tolerances
    code, _ = execute(replace(script, text=script.text+capture(step.step_id, language)), directory)
    assert code == 0, f"Run all original checks in the {language} script in {directory}"
    observed = np.loadtxt(directory/"original.tsv")
    np.testing.assert_allclose(observed, expected, rtol=1e-10, atol=0)
    assert len(json.loads((directory/"numeric_pairs.json").read_bytes())) >= 11
    return step


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("shift,offset,scale", [
    (0,0,1), (10**8,0,1), (-10**12,0,1), (0,10**12,1),
    (0,0,10**14), (0,0,1e16), (10**12, -10**10, 1),
])
def test_restore_units_and_the_full_joint_covariance(tmp_path, language, shift, offset, scale):
    data = source_values(shift, offset, scale)
    run, model = analysis(tmp_path, data, y="outcome", x=["distance"])
    expected = independent_hc3(data, offset, shift, scale)
    actual = [model["coefficients"][term][field] for field in ("estimate","std_error")
              for term in ("Intercept","distance")]
    np.testing.assert_allclose(actual, expected[:4], rtol=1e-10, atol=0)
    replay(run, language, expected)


@pytest.mark.parametrize("kind", ["integer", "dot", "mixed", "nullable"])
@pytest.mark.parametrize("shift", [2**55, -(2**55), 2**63+35])
def test_preserve_csv_digits_and_subtract_before_the_script_converts_to_float(tmp_path, shift, kind):
    values = source_values(0, 0, 1)
    values["distance"] = pd.array([shift+i for i in range(1,61)], dtype="UInt64" if shift >= 2**63 else "Int64")
    if kind == "nullable":
        values.loc[4,"outcome"] = np.nan
        values.loc[7,"distance"] = pd.NA
    expected = independent_hc3(values, 0, shift, 1)
    exported = values.copy()
    if kind != "integer":
        def spell(x):
            if pd.isna(x):
                return ""
            return f"{int(x)*10}e-1" if kind=="mixed" and int(x)%2 else f"{int(x)}.0"

        exported["distance"] = [spell(v) for v in values.distance]
    run, _ = analysis(tmp_path, exported, y="outcome", x=["distance"])
    replay(run, "python", expected)
    for language in ("r","stata"):
        with pytest.raises(ScriptExportRefusal, match="distance.*Python") as refused:
            bundle(run, language)
        assert refused.value.code == "INEXACT_INTEGER"


@pytest.mark.parametrize("target", ["t", 38, 40])
@pytest.mark.parametrize("language", LANGUAGES)
def test_plan_and_native_checks_never_replace_a_supported_tail_by_zero(tmp_path, language, target):
    from test_v192_tail_probabilities import saved_iv

    if target == "t":
        run, model = analysis(tmp_path, source_values(0, 10**12, 1), y="outcome", x=["distance"])
        key, term = "model:ols_1", "Intercept"
    else:
        run, model = saved_iv(tmp_path, target)
        key, term = "model:iv_2sls_1", "x1"
    row = model["coefficients"][term]
    directory, plan, script = bundle(run, language, key)
    step = plan.steps[-1]
    expected = step.expected["statistics"][term]
    assert expected["p_value"] == row["p_value"], "Use the recorded two-sided tail in every delivery"
    assert step.parameters["log_probabilities"][term] == pytest.approx(row["log_p_value"], abs=1e-10)
    code, _ = execute(script, directory)
    assert code == 0, directory
    checks = json.loads((directory/"numeric_pairs.json").read_bytes())
    log_checks = [c for c in checks if c["expected"] < 0 and abs(c["expected"]-row["log_p_value"]) < 1e-10]
    assert len(log_checks) == 1
    assert abs(log_checks[0]["actual"]-row["log_p_value"]) < 1e-8
    if language != "stata":
        result = f"results[{step.step_id!r}]" if language == "python" else f"results[[{step.step_id!r}]]"
        if language == "python":
            assertion = f"assert {result}['p'][{term!r}] == {row['p_value']!r}"
        else:
            value = f"{result}$p[[{term!r}]]"
            assertion = f"stopifnot({value} == {row['p_value']!r})" if row["p_value"] else f"stopifnot(is.na({value}))"
        verify, _, second = bundle(run, language, key)
        assert execute(replace(second, text=second.text + "\n" + assertion + "\n"), verify)[0] == 0, verify


@pytest.mark.parametrize("field,value", [
    ("version",True), ("version",2), ("units",{"distance":3}), ("units",{"distance":0}),
    ("shifts",{"distance":"0;exit"}), ("units",{"outcome":2}), ("shifts",{"unfitted":1}),
    ("shifts",{"distance":True}), ("shifts",{"distance":2**100}), ("units",{"distance":2.**-1074}),
])
def test_untrusted_coordinate_plan_cannot_produce_an_invalid_worksheet(tmp_path,field,value):
    run, _ = analysis(tmp_path, source_values(10**12,0,1), y="outcome",x=["distance"])
    _, plan, _ = bundle(run,"python")
    raw = plan.to_dict()
    raw["steps"][-1]["parameters"]["linear_coordinates"][field] = value
    for lang in LANGUAGES:
        with pytest.raises(ScriptExportRefusal):
            export_script(ScriptPlan.from_dict(raw),lang,require_native=True)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("restricted", [True, False])
def test_survey_design_selects_domain_in_original_units_before_translation(tmp_path, language, restricted, monkeypatch):
    from pathlib import Path
    from consistency_cases import survey_data

    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]/"backend"))
    data = survey_data()
    shift = 10**12
    run, model = analysis(tmp_path, data.assign(x=data.x+shift), mode="auto", sampling_weight="wt",
                          survey_strata_col="stratum", survey_psu_col="psu",
                          survey_subpop=f"x >= {shift}" if restricted else "")
    assert model["survey_design"]["inference_degf"] == 6
    directory, _, script = bundle(run, language)
    assert execute(script, directory)[0] == 0, directory


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("settings", [
    {"covariance":"unadjusted"}, {"covariance":"robust"}, {"covariance":"hc3"},
    {"covariance":"clustered","entity_col":"group"},
    {"model_options":{"covariance":"hac","time_order":"time","hac_lags":2}},
    {"frequency_weight":"fw"}, {"analysis_weight":"aw"},
])
def test_multiple_transformed_regressors_keep_the_declared_uncertainty(tmp_path, language, settings):
    from test_script_export_model_oracles import frame

    data = frame()
    data = data.assign(x=10**9+data.x, z=data.z*1e-13)
    run, _ = analysis(tmp_path, data, mode="auto", x=("x","z"), **settings)
    directory, plan, script = bundle(run, language)
    meta = plan.steps[-1].parameters["linear_coordinates"]
    assert set(meta["shifts"]) == {"x"} and set(meta["units"]) == {"z"}
    assert execute(script, directory)[0] == 0, directory


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("lags",[None, 0, 1, 5])
def test_check_executed_hac_interval_even_when_zero_or_default(tmp_path,language,lags):
    from test_script_export_model_oracles import frame

    data = frame().sample(frac=1, random_state=182)
    options = {"covariance":"hac", "time_order":"time"}
    if lags is not None:
        options["hac_lags"] = lags
    run, model = analysis(tmp_path, data, x=("x","z"), model_options=options)
    directory, plan, script = bundle(run, language)
    actual = model["covariance_evidence"]["hac"]
    assert plan.steps[-1].parameters["hac_lags"] == actual["lags"]
    if lags is not None:
        assert lags == actual["lags"]
    assert execute(script,directory)[0] == 0, directory


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("separator", ["||", "."])
def test_stratum_and_unit_collisions_verify_against_restored_coefficients(tmp_path, language, separator, monkeypatch):
    from pathlib import Path
    from consistency_cases import design_fit
    from test_v192_psu_identity import labels

    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]/"backend"))
    run, result = design_fit(tmp_path, labels(delimiter=separator))
    assert result["survey_design"]["n_psu"] == 8
    directory, _, script = bundle(run, language)
    assert execute(script,directory)[0] == 0, directory


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("field", ["coefficients", "std_errors"])
def test_a_wrong_zero_in_original_units_cannot_pass_an_absolute_tolerance(tmp_path,language,field):
    run, _ = analysis(tmp_path, source_values(0,0,1e16), y="outcome",x=["distance"])
    directory, plan, _ = bundle(run,language)
    altered = plan.to_dict()
    saved = altered["steps"][-1]["expected"][field]
    assert 0 < saved["distance"] < 1e-14
    saved["distance"] = 0.
    export = export_script(ScriptPlan.from_dict(altered), language, require_native=True)
    code, _ = execute(export,directory)
    assert code != 0, "Check the coefficient and its standard error in the solver's units too"


@pytest.mark.parametrize("language", LANGUAGES)
def test_real_term_named_like_an_intercept_cannot_be_discarded_in_a_script(tmp_path,language):
    data = source_values(10**9,0,1).rename(columns={"distance":"const"})
    run, result = analysis(tmp_path, data, y="outcome",x=["const"])
    assert set(result["coefficients"]) == {"Intercept","const"}
    directory, _, script = bundle(run,language)
    assert execute(script,directory)[0] == 0, directory

@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("spelling", ["whole","dot","exponent"])
def test_exactly_spaced_integers_share_the_same_numeric_fit_and_export(tmp_path, language, spelling):
    unit = 10**16
    numbers = source_values(0, 0, unit)
    expected = independent_hc3(numbers, 0, 0, unit)
    if spelling == "dot":
        numbers["distance"] = numbers.distance.astype(str) + ".0"
    if spelling == "exponent":
        numbers["distance"] = numbers.distance.astype(str) + "e0"
    run, model = analysis(tmp_path, numbers, y="outcome", x=["distance"])
    actual = [model["coefficients"][name][key] for key in ("estimate","std_error")
              for name in ("Intercept","distance")]
    np.testing.assert_allclose(actual, expected[:4], rtol=1e-10, atol=0)
    replay(run, language, expected)

@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("grid", [0, 1, True, 3, 2**128, "2", None])
def test_integer_proof_must_be_an_exact_binary_unit(tmp_path, language, grid):
    run, _ = analysis(tmp_path, source_values(0, 0, 10**16), y="outcome", x=["distance"])
    _, plan, _ = bundle(run, "python")
    raw = plan.to_dict()
    raw["steps"][-1]["parameters"]["linear_coordinates"]["integer_units"] = {"distance":grid}
    with pytest.raises(ScriptExportRefusal):
        export_script(ScriptPlan.from_dict(raw), language, require_native=True)


@pytest.mark.parametrize("language", LANGUAGES)
def test_exact_signed_span_larger_than_int64_cannot_wrap_in_a_generated_script(tmp_path, language):
    unit = 2**58
    numbers = source_values(0, 0, 1)
    numbers["distance"] = (numbers.distance-30)*unit
    expected = independent_hc3(numbers, 0, 0, unit)
    run, model = analysis(tmp_path, numbers, y="outcome", x=["distance"])
    assert model["coefficients"]["distance"]["estimate"] == pytest.approx(expected[1], rel=1e-11, abs=0)
    replay(run, language, expected)

@pytest.mark.parametrize("language", LANGUAGES)
def test_an_inexact_unit_cannot_reach_the_model_even_when_rounding_would_hide_it(tmp_path, language):
    run, _ = analysis(tmp_path, source_values(0, 0, 10**16), y="outcome", x=["distance"])
    directory, _, script = bundle(run, language)
    first = 10**16 + 1
    marker, damaged = {
        "python": ("wb_raw = wb_frame['distance']", f"wb_frame.loc[0, 'distance'] = {first}"),
        "r": ("wb_number <- wb_parse_float(wb_digits)", f'wb_digits[1] <- "{first}"'),
        "stata": ("generate double distance = real(", f'replace `wb_digits0\' = "{first}" in 1'),
    }[language]
    assert script.text.count(marker) == 1
    changed = script.text.replace(marker, damaged+"\n"+marker)
    assert execute(replace(script, text=changed), directory)[0] != 0


def fitted_contrast(folder, shift, offset=0, **settings):
    day = np.arange(1, 61)
    data = pd.DataFrame(dict(distance=day+shift, outcome=5+2*day+((day-1)%3-1)*.3,
                             unit=(day-1)//5, weight=1, region=(day-1)//30))
    if offset:
        data["outcome"] = offset+50+20*day+((day-1)%3-1)*3
    run, model = analysis(folder, data, y="outcome", x=["distance"], **settings)
    kernel = json.loads((run/"model_results/inference_kernels/ols_1.json").read_bytes())
    return run, model, kernel


def at_coordinate(operation, shift, offset=0):
    terms = {"Intercept": 1, "distance": shift+32}
    if operation == "wald":
        return {"constraints": [{"terms": terms, "value": offset+(691 if offset else 69.067)}]}
    if operation == "nlcom":
        return {"expression": f"Intercept + b['distance'] * {shift+32} - {offset}"}
    return {"terms": terms, "constant": -offset}


@pytest.mark.parametrize("shift", [10**8, 10**12, 2**55, -(2**55)])
@pytest.mark.parametrize("operation", ["lincom","nlcom","wald"])
def test_postestimation_keeps_the_fitted_basis_when_an_origin_moves(tmp_path, shift, operation):
    from scipy import stats
    from workbench.postestimation.registry import run_operation

    _, _, kernel = fitted_contrast(tmp_path, shift)
    result = run_operation(operation, [kernel], at_coordinate(operation, shift))
    data = source_values(0, 0, 1)
    data.distance -= 32
    mean, _, se = independent_hc3(data,0,0,1)[:3]
    if operation == "wald":
        statistic = ((mean-69.067)/se)**2
        assert result["statistic"] == pytest.approx(statistic, abs=2e-10)
        assert result["p_value"] == pytest.approx(stats.f.sf(statistic,1,58), abs=2e-12)
        assert result["p_value"] < .05
    else:
        assert result["estimate"] == pytest.approx(mean, abs=2e-12)
        assert result["std_error"] == pytest.approx(se, abs=2e-13)
        assert result["p_value"] == pytest.approx(2*stats.t.sf(mean/se,58),rel=1e-10,abs=0)


@pytest.mark.parametrize("operation", ["lincom","nlcom","wald"])
def test_response_origin_and_integer_weights_are_removed_before_rounding(tmp_path, operation):
    from workbench.postestimation.registry import run_operation

    shift, offset = 2**55+3, 2**58+7
    _, _, kernel = fitted_contrast(tmp_path, shift, offset)
    result = run_operation(operation,[kernel],at_coordinate(operation, shift, offset))
    if operation == "wald":
        assert result["statistic"] == pytest.approx(((690.0100027785496-691)/.328101546159304)**2, abs=2e-10)
    else:
        assert result["estimate"] == pytest.approx(690.0100027785496,abs=2e-12)
        assert result["std_error"] == pytest.approx(.328101546159304,abs=2e-13)


@pytest.mark.parametrize("operation", ["lincom","nlcom","wald"])
def test_survey_contrasts_use_the_final_design_covariance_before_restoring_units(tmp_path, operation):
    from workbench.postestimation.registry import run_operation

    results = []
    for origin in (0,10**12):
        folder = tmp_path/str(origin)
        folder.mkdir()
        _, _, kernel = fitted_contrast(folder,origin,sampling_weight="weight",
                                        survey_strata_col="region",survey_psu_col="unit")
        results.append(run_operation(operation,[kernel],at_coordinate(operation,origin)))
    for field in ("estimate","std_error","statistic","p_value"):
        if field in results[0]:
            assert results[1][field] == pytest.approx(results[0][field], rel=1e-9, abs=0)


@pytest.mark.parametrize("language", ["python","r","stata"])
@pytest.mark.parametrize("operation", ["lincom","nlcom","wald"])
def test_reproduced_contrasts_are_evaluated_before_reposting_large_offsets(tmp_path,language,operation):
    from test_v192_tail_probabilities import recorded_post

    shift = 10**12
    run, model, _ = fitted_contrast(tmp_path,shift)
    target = recorded_post(run,model,operation,at_coordinate(operation,shift))
    directory, plan, script = bundle(run,language,target)
    assert execute(script,directory)[0] == 0, directory
    facts = json.loads((directory/"numeric_pairs.json").read_bytes())
    from scipy import stats

    expected = (stats.f.sf(((69.00100027785496-69.067)/.0328101546159304)**2,1,58)
                if operation=="wald" else .0328101546159304)
    assert any(abs(pair["expected"]-expected)<1e-11 and abs(pair["actual"]-expected)<1e-9
               for pair in facts), "Every program must evaluate the contrast on the fitted basis"


@pytest.mark.parametrize("method", ["survey","survey_residual","robust","clustered"])
@pytest.mark.parametrize("language", ["python","r","stata"])
def test_postestimation_design_uses_its_own_joint_test_and_df(tmp_path,method,language):
    from test_v192_tail_probabilities import recorded_post

    if method.startswith("survey"):
        options = dict(sampling_weight="weight",survey_psu_col="unit",survey_strata_col="region",
                       survey_df="design_minus_p" if method.endswith("residual") else "design")
    else:
        options = dict(covariance=method)
        if method=="clustered":
            options["entity_col"] = "unit"
    shift = 10**12
    run,model,kernel = fitted_contrast(tmp_path,shift,**options)
    test = at_coordinate("wald",shift)
    test["constraints"].append({"terms":{"distance":1}, "value":2})
    target = recorded_post(run,model,"wald",test)
    directory,plan,script = bundle(run,language,target)
    assert execute(script,directory)[0] == 0, directory
    expected = plan.steps[-1].expected["statistics"]["test"]
    assert expected["df_denominator"] == kernel["df_resid"] - (1 if method=="survey" else 0)


@pytest.mark.parametrize("language", ["python","r","stata"])
def test_nonlinear_function_of_a_stable_contrast_is_also_centered(tmp_path,language):
    from workbench.postestimation.registry import run_operation
    from test_v192_tail_probabilities import recorded_post

    shift = 10**12
    run,model,kernel = fitted_contrast(tmp_path,shift)
    options = {"expression":f"log(Intercept + {shift+32}*distance)"}
    actual = run_operation("nlcom",[kernel],options)
    assert actual["estimate"] == pytest.approx(np.log(69.00100027785496), abs=1e-13)
    assert actual["std_error"] == pytest.approx(.0328101546159304/69.00100027785496, rel=1e-8, abs=0)
    target = recorded_post(run,model,"nlcom",options)
    directory,_,script = bundle(run,language,target)
    assert execute(script,directory)[0] == 0, directory


@pytest.mark.parametrize("damage", [
    {"intercept":"other"}, {"estimate":None}, {"row":[]}, {"column":[1.]},
    {"response":"NaN"}, {"offsets":{"bad":"0"}}, {"offsets":{"distance":"3.14159265"}},
    {"row":[True,0]}, {"bad":0}, {"estimate":1e20}
])
def test_a_damaged_contrast_basis_cannot_be_substituted_for_the_recorded_model(tmp_path,damage):
    from workbench.contracts.model.inference_kernel import InferenceKernelError,validate_inference_kernel

    _, _, kernel = fitted_contrast(tmp_path,10**12)
    meta = kernel["linear_basis"]
    validate_inference_kernel(kernel)
    with pytest.raises(InferenceKernelError,match="centered inference"):
        validate_inference_kernel(dict(kernel,linear_basis={**meta,**damage}))


def test_missing_basis_cannot_silently_turn_an_indeterminate_variance_into_a_number(tmp_path):
    from workbench.postestimation.registry import PostestimationRefusal,run_operation

    _,_,kernel = fitted_contrast(tmp_path,10**12)
    kernel.pop("linear_basis")
    for operation in ("lincom","nlcom","wald"):
        with pytest.raises(PostestimationRefusal,match="distance.*(origin|refit|center)"):
            run_operation(operation,[kernel],at_coordinate(operation,10**12))


@pytest.mark.parametrize("spelling",["{n}", "{n}.0", "{n}0e-1"])
def test_contrast_coordinates_keep_exact_constants_from_the_validated_expression(tmp_path,spelling):
    from workbench.postestimation.registry import run_operation

    shift, offset = 2**55+3, 2**58+7
    _, _, kernel = fitted_contrast(tmp_path, shift, offset)
    count, base = [spelling.format(n=n) for n in (shift+32,offset)]
    estimate = run_operation("nlcom",[kernel],{"expression":f"Intercept + {count}*distance - {base}"})
    assert estimate["estimate"] == pytest.approx(690.0100027785496, abs=2e-12)


@pytest.mark.parametrize("spec", ["1e999*distance", "1e-999*distance + Intercept",
                                   "Intercept + 1e300*distance*1e300", "1e-300*distance*1e-300 + Intercept"])
def test_unrepresentable_combinations_name_the_term_and_recommend_rescaling(tmp_path,spec):
    from workbench.postestimation.registry import PostestimationRefusal,run_operation

    _,_,kernel = fitted_contrast(tmp_path,10**12)
    with pytest.raises(PostestimationRefusal,match="distance.*rescale"):
        run_operation("nlcom",[kernel],{"expression":spec})


@pytest.mark.parametrize("operation", ["lincom","wald"])
@pytest.mark.parametrize("weight", [1e308,10**350])
def test_unusable_weight_cannot_overflow_inside_a_translated_kernel(tmp_path, operation, weight):
    from workbench.postestimation.registry import PostestimationRefusal,run_operation

    _,_,kernel = fitted_contrast(tmp_path,10**12)
    test = {"terms":{"Intercept":weight,"distance":1.}}
    with pytest.raises(PostestimationRefusal,match="Intercept.*(finite|rescale)"):
        run_operation(operation,[kernel],test if operation=="lincom" else {"constraints":[test]})


@pytest.mark.parametrize("operation",["wald","lincom"])
def test_hypothesis_terms_survive_the_browser_numeric_boundary(tmp_path,operation):
    from test_v192_tail_probabilities import recorded_post
    from workbench.http.runs_routes import get_run_endpoint

    shift, offset = 2**55+3, 2**58+7
    run,model,_ = fitted_contrast(tmp_path,shift,offset)
    recorded_post(run,model,operation,at_coordinate(operation,shift,offset))
    result = get_run_endpoint(run.name,str(run.parent.parent))["post_estimation_results"][0]["result"]
    hypothesis = result["constraints"][0] if operation=="wald" else result
    assert hypothesis["terms"]["distance"] == str(shift+32)
    assert hypothesis["terms"]["Intercept"] == 1
    if operation=="wald":
        assert hypothesis["value"] == str(offset+691)
    else:
        assert hypothesis["constant"] == str(-offset)
    assert isinstance(result["p_value"],float)

@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("kind", ["model","lincom"])
@pytest.mark.parametrize("factor", [0., 2.])
def test_small_but_representable_probabilities_cannot_pass_as_wrong_multiples(tmp_path,language,kind,factor):
    from test_v192_tail_probabilities import recorded_post

    run,model,_ = fitted_contrast(tmp_path,10**12)
    target = "model:ols_1" if kind=="model" else recorded_post(run,model,kind,{"terms":{"distance":1}})
    directory, plan, _ = bundle(run,language,target)
    damaged = plan.to_dict()
    statistic = damaged["steps"][-1]["expected"]["statistics"]["distance" if kind=="model" else "test"]
    assert 0 < statistic["p_value"] < 1e-100
    statistic["p_value"] *= factor
    export = export_script(ScriptPlan.from_dict(damaged),language,require_native=True)
    assert execute(export,directory)[0] != 0, "Bind small probabilities to the scale of their reference distribution"

@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("replacement", [0., 1e-318, None])
def test_log_and_linear_references_must_describe_the_same_tail(tmp_path,language,replacement):
    from test_v192_tail_probabilities import saved_iv

    run, _ = saved_iv(tmp_path,38)
    _, plan, _ = bundle(run,language,"model:iv_2sls_1")
    damaged = plan.to_dict()
    terminal = damaged["steps"][-1]
    terminal["expected"]["statistics"]["x1"]["p_value"] = replacement
    with pytest.raises(ScriptExportRefusal, match="x1"):
        export_script(ScriptPlan.from_dict(damaged),language,require_native=True)

@pytest.mark.parametrize("target", [38., 40.])
@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("operation", ["model", "lincom"])
def test_script_must_check_unrepresentable_tails_instead_of_skipping_them(tmp_path,target,language,operation):
    from test_v192_tail_probabilities import recorded_post, saved_iv

    run, model = saved_iv(tmp_path,target)
    key = "model:iv_2sls_1" if operation=="model" else recorded_post(run,model,operation,{"terms":{"x1":1}})
    _, plan, _ = bundle(run,language,key)
    damaged = plan.to_dict()
    del damaged["steps"][-1]["parameters"]["log_probabilities"]
    with pytest.raises(ScriptExportRefusal,match="log"):
        export_script(ScriptPlan.from_dict(damaged),language,require_native=True)


def test_old_script_policy_keeps_absolute_checks_for_historical_fits(tmp_path,monkeypatch):
    from workbench.contracts.model import result_versions

    monkeypatch.setattr(result_versions,"CURRENT_FIT_POLICY",6)
    run, _, _ = fitted_contrast(tmp_path,0)
    directory, plan, script = bundle(run,"python")
    assert "fit_policy_version" not in plan.steps[-1].parameters
    assert execute(script,directory)[0] == 0
    pairs = json.loads((directory/"numeric_pairs.json").read_bytes())
    probabilities = [p for p in pairs if p["label"].endswith(":statistics.p_value")]
    assert len(probabilities)==2 and all((p["abs"],p["rel"]) == (1e-6,0.) for p in probabilities)



@pytest.mark.parametrize("damage", [None, "fit", "kernel", "form"])
def test_completed_quantile_export_binds_its_actual_inference_method(tmp_path, damage):
    from workbench.contracts.model.script_results import quantile_completed_input
    from workbench.script_export.builder import build_script_plan
    from test_v192_joint_quantiles import joint_data

    data = joint_data()
    options = dict(quantiles=[.5, .51], bootstrap_reps=0)
    run, packet = analysis(tmp_path, data, "quantile_regression", model_options=options)
    kernel = json.loads((run / "model_results/inference_kernels/quantile_regression_1.json").read_bytes())
    form = json.loads((run / "run_inputs.json").read_bytes())["form"]
    if damage:
        if damage == "fit":
            packet["fits"]["0.51"]["inference_method"] = "unadjusted"
        elif damage == "kernel":
            kernel["covariance_estimator"] = "nonrobust"
        else:
            form["fit_policy_version"] = 6
        with pytest.raises(ValueError, match="inference"):
            quantile_completed_input(packet, kernel, data, form, "y", ["x"], options)
    else:
        built = build_script_plan(run.parent.parent, run.name, "model:quantile_regression_1")
        step = built.plan.steps[-1]
        assert step.parameters["covariance"] == packet["fits"]["0.5"]["inference_method"]
        assert step.expected["std_errors"]["x"] == packet["coefficients"]["x"]["std_error"]
        with pytest.raises(ScriptExportRefusal, match="Native export unavailable"):
            export_script(built.plan, "r", require_native=True)


@pytest.mark.parametrize("n,slope,se", [
    (64,1.985675194172272,.0858573178256643),
    (120,1.999570404502024,.0752920704696485),
    (253,2.125579117843731,.0661430003509172),
])
def test_hac_uses_only_the_lag_contract_declared_for_that_estimator(tmp_path, n, slope, se):
    from workbench.script_export.builder import build_script_plan

    rng = np.random.default_rng(1234)
    z, x, noise, u = rng.normal(size=(4, n))
    d = z + noise
    data = pd.DataFrame(dict(y=2*d + .2*x + u, d=d, z=z, x=x))
    run, packet = analysis(tmp_path, data, "iv_2sls", mode="auto", iv_endog=["d"], iv_instruments=["z"],
                           covariance="hac")
    plan = build_script_plan(run.parent.parent, run.name, "model:iv_2sls_1").plan
    step = plan.steps[-1]
    assert step.parameters["covariance"] == "hac" and step.parameters["hac_lags"] is None
    assert step.expected["std_errors"]["d"] == packet["coefficients"]["d"]["std_error"]
    assert abs(step.expected["coefficients"]["d"]-slope) < 1e-13
    assert abs(step.expected["std_errors"]["d"]-se) < 1e-14
    for language in LANGUAGES:
        with pytest.raises(ScriptExportRefusal) as exc:
            export_script(plan, language, require_native=True)
        assert exc.value.code == "NOT_FULLY_NATIVE"



@pytest.mark.parametrize("field,value", [("time_order", "date"), ("hac_lags", 0)])
def test_undeclared_hac_input_is_never_silently_exported(field, value):
    from workbench.script_export.builder import _verified_hac_lags

    for form, options in (({field: value}, {}), ({}, {field: value})):
        with pytest.raises(ScriptExportRefusal, match="time order"):
            _verified_hac_lags(form, options, {"model_type":"iv_2sls"}, {})
    with pytest.raises(ScriptExportRefusal, match="HAC lags"):
        _verified_hac_lags({}, {field: value}, {"model_type":"ols","nobs":80}, {})
