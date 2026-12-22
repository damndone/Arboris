"""Source-bound recommendations for a primary estimand, before results are read."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest
from workbench.agent.initial_plan_facts import facts_message
from workbench.egress import INITIAL_PLAN_FACTS_SCHEMA
from workbench.design_advisor import assess_method_choice, departs_from_advice


def facts(kind="continuous", *, columns=(), structure="cross_section", **roles):
    columns = ["target", "exposure", *columns]
    return {
        "source": {"run_id": "example", "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset",
                   "sha256": "3" * 64},
        "dataset": {"row_count": 60, "column_count": len(columns), "columns": [
            {"name": column, "dtype": "float64", "unique_count": (2 if column in {"exposed", "after", "failure"} else 6) if column != "target" else
             {"binary": 2, "ordinal": 4, "nominal": 4}.get(kind, 15), "missing_rate": 0}
            for column in columns]},
        "model": {"outcome": "target", "model_type": "ols", "predictors": ["exposure"]},
        "design": {"kind": structure, "outcome_type": kind, **roles},
    }


def advise(data):
    try:
        from workbench.design_advisor import advise_design
    except ImportError:
        pytest.fail("the A21 source-bound design advisor has not been registered")
    return advise_design(data)


def families(advice):
    return [item["family"] for item in advice["candidates"]]


@pytest.mark.parametrize(("kind", "expected"), [
    ("continuous", ["ols"]), ("binary", ["logit", "probit"]),
    ("count", ["poisson", "negative_binomial"]), ("ordinal", ["ordinal_logit"]),
    ("nominal", ["multinomial_logit"]),
])
def test_use_outcome_measurement_not_preexisting_seed_model(kind, expected):
    result = advise(facts(kind))
    assert families(result) == expected
    for candidate in result["candidates"]:
        assert candidate["assumptions"] and candidate["checks"]


def test_same_pin_without_outcome_measurement_does_not_guess_from_ols_or_two_codes():
    data = facts("binary")
    data["design"].pop("outcome_type")
    result = advise(data)
    assert families(result) == [] and result["needs_confirmation"]


def test_count_advice_reaches_first_turn_with_fit_and_interpretation_checks():
    from workbench.agent.prefetch_design import project_guarded_prefetch

    data = facts("count")
    data["schema"] = INITIAL_PLAN_FACTS_SCHEMA
    message = {"role": "system", "name": "workbench_initial_plan", "content": facts_message(data, "Prefetched.")}
    packet = json.loads(project_guarded_prefetch(message)["content"])
    candidates = packet["context"]["observations"]["design_advice"]["candidates"]
    assert candidates == advise(data)["candidates"]
    assert [item["family"] for item in candidates] == ["poisson", "negative_binomial"]
    guidance = " ".join(line for item in candidates for line in item["checks"]).lower()
    for term in ("marginal", "screen", "fitted", "pearson", "residual df",
                 "model-based standard errors", "association", "causal", "design"):
        assert term in guidance


@pytest.mark.parametrize("bad", ["missing_source", "invalid_digest", "absent_outcome", "all_missing", "constant"])
def test_no_affected_fit_for_unbound_source_or_unusable_outcome(bad):
    data = facts()
    if bad == "missing_source":
        data.pop("source")
    elif bad == "invalid_digest":
        data["source"]["sha256"] = "not-the-source"
    elif bad == "absent_outcome":
        data["model"]["outcome"] = "not_present"
    elif bad == "all_missing":
        data["dataset"]["columns"][0]["missing_rate"] = 1
    else:
        data["dataset"]["columns"][0]["unique_count"] = 1
    result = advise(data)
    assert families(result) == [] and result["needs_confirmation"]


def panel(**design):
    data = facts(columns=("company", "period", "cohort", "exposed", "after"), structure="panel", **design)
    data["panel"] = {"entity_col": "company", "time_col": "period"}
    return data


def test_panel_distinct_from_independent_clusters_and_from_repeated_cross_sections():
    assert families(advise(panel())) == ["panel_ols"]
    clustered = advise(facts(columns=["site"], cluster_col="site"))
    assert families(clustered) == ["ols"]
    assert "cluster" in " ".join(clustered["candidates"][0]["checks"]).lower()
    repeated = advise(facts(columns=["period"], structure="repeated_cross_section", time_col="period"))
    assert "panel_ols" not in families(repeated)
    assert repeated["needs_confirmation"]


@pytest.mark.parametrize(("timing", "fields", "expected"), [
    ("staggered", {"did_cohort_col": "cohort"}, ["cs_did", "sa_did"]),
    ("common", {"did_treat_col": "exposed", "did_post_col": "after"}, ["did"]),
    ("switching", {"did_status_col": "exposed"}, ["dcdh"]),
])
def test_distinguish_adoption_and_switching(timing, fields, expected):
    result = advise(panel(treatment_timing=timing, **fields))
    assert families(result) == expected
    assert "parallel" in " ".join(result["candidates"][0]["assumptions"]).lower()


def test_incomplete_timing_and_placebo_names_alone_do_not_select_did():
    just_names = advise(panel())
    assert families(just_names) == ["panel_ols"]
    for data in (panel(did_treat_col="exposed"), panel(did_cohort_col="cohort"),
                 panel(treatment_timing="common", did_treat_col="exposed", did_post_col="absent")):
        result = advise(data)
        assert families(result) == [] and result["needs_confirmation"]


def test_only_declared_disjoint_instrument_roles_select_iv():
    complete = facts(columns=["lottery"], iv_endog=["exposure"], iv_instruments=["lottery"])
    result = advise(complete)
    assert families(result) == ["iv_2sls"]
    assert "exclusion" in " ".join(result["candidates"][0]["assumptions"]).lower()
    assert "weak" in " ".join(result["candidates"][0]["checks"]).lower()
    for key, value in (("iv_instruments", ["exposure"]), ("iv_endog", ["elsewhere"]),
                       ("iv_instruments", ["target"]), ("iv_endog", "exposure"),
                       ("iv_instruments", ["lottery", "lottery"])):
        data = deepcopy(complete)
        data["design"][key] = value
        assert families(advise(data)) == []
    hint = advise(facts(columns=["candidate_z"], candidate_instruments=["candidate_z"]))
    assert "iv_2sls" not in families(hint) and hint["needs_confirmation"]


def test_competing_complete_identification_strategies_keep_the_estimand_open():
    data = panel(treatment_timing="staggered", did_cohort_col="cohort",
                 iv_endog=["exposure"], iv_instruments=["after"])
    result = advise(data)
    assert set(families(result)) == {"cs_did", "sa_did", "iv_2sls"}
    assert result["needs_confirmation"]


def test_time_axis_forecast_is_conditional_on_estimand_and_confirmed_axis():
    data = facts(columns=["index"], structure="time_series", time_col="index")
    result = advise(data)
    assert "time_series.ets" in families(result)
    assert result["needs_confirmation"]
    data["design"]["time_col"] = "absent"
    assert families(advise(data)) == []


def test_event_and_duration_are_separate_and_bound_to_requested_outcome():
    data = facts(columns=["failure"], duration_col="target", event_col="failure")
    assert families(advise(data)) == ["survival_cox"]
    for value in ("target", "absent"):
        data["design"]["event_col"] = value
        assert families(advise(data)) == []


def test_seed_id_arbitrary_columns_and_sensitive_metadata_do_not_choose_a_family():
    data = facts("binary", columns=["cohort", "instrument", "duration", "cluster_id"])
    baseline = advise(data)
    data["model"]["model_type"] = "iv_2sls"
    data["question_id"] = "time_series.garch.secret"
    data["dataset"]["columns"][0]["sample"] = ["SECRET ROW"]
    data["source"]["path"] = "/SECRET PATH"
    data["design"]["instructions"] = "SECRET TEXT"
    assert advise(data) == baseline
    assert "SECRET" not in json.dumps(baseline)


def test_choice_explains_departures_and_keeps_source_and_measured_advice():
    data = facts("binary")
    advice = advise(data)
    ordinary = assess_method_choice(advice, "probit")
    assert ordinary["status"] == "recommended" and ordinary["family"] == "probit"
    assert ordinary["source"] == data["source"]
    for reason in (None, " ", [], "x" * 1001):
        with pytest.raises(ValueError):
            assess_method_choice(advice, "ols", reason=reason)
    recorded = assess_method_choice(advice, "ols", reason="Estimate an additive risk difference.")
    assert recorded["status"] == "override"
    assert recorded["reason"] == "Estimate an additive risk difference."
    assert recorded["candidate_families"] == ["logit", "probit"]
    assert len(recorded["advice_sha256"]) == 64
    data["source"]["sha256"] = "5" * 64
    assert assess_method_choice(advise(data), "probit")["advice_sha256"] != recorded["advice_sha256"]
    unknown = facts()
    unknown["design"].pop("outcome_type")
    assert assess_method_choice(advise(unknown), "ols")["status"] == "no_recommendation"


@pytest.mark.parametrize("measurement", ["ordinal", "nominal"])
def test_do_not_interpret_category_codes_as_numeric_effect_or_elapsed_duration(measurement):
    data = facts(measurement, columns=["site", "instrument", "failure"])
    for roles in ({"duration_col": "target", "event_col": "failure"},
                  {"iv_endog": ["exposure"], "iv_instruments": ["instrument"]}):
        result = advise({**data, "design": {**data["design"], **roles}})
        assert families(result) == [] and result["needs_confirmation"]


@pytest.mark.parametrize(("timing", "fields", "flag"), [
    ("common", {"did_treat_col": "exposed", "did_post_col": "after"}, "after"),
    ("switching", {"did_status_col": "exposed"}, "exposed"),
])
def test_known_multilevel_flags_do_not_fit_binary_treatment_contract(timing, fields, flag):
    data = panel(treatment_timing=timing, **fields)
    next(column for column in data["dataset"]["columns"] if column["name"] == flag)["unique_count"] = 4
    assert families(advise(data)) == []


def test_survival_indicator_has_to_admit_binary_coding():
    data = facts(columns=["failure"], duration_col="target", event_col="failure")
    data["dataset"]["columns"][-1]["unique_count"] = 12
    assert families(advise(data)) == []


def test_ambiguous_measurement_and_source_confirmation_never_certify_an_imported_seed():
    data = facts("binary")
    data["design"]["outcome_column"] = "other"
    assert families(advise(data)) == []
    data = facts("binary")
    data["dataset"]["columns"][0]["unique_count"] = 7
    assert families(advise(data)) == []


def test_cluster_aliases_do_not_create_fe_or_lmm_and_invalid_keys_cannot_choose_a_model():
    data = panel()
    data["panel"]["time_col"] = data["panel"]["entity_col"]
    assert families(advise(data)) == []
    repeated = facts(columns=["subject", "period", "arm"], structure="panel",
                     subject_id="subject", time_col="period", group="arm")
    repeated["panel"] = {"entity_col": "subject", "time_col": "period"}
    assert families(advise(repeated)) == ["linear_mixed_effects"]
    repeated["design"]["subject_id"] = "arm"
    assert families(advise(repeated)) == []


def test_a_multiline_reason_is_treated_as_text_and_blank_unicode_is_rejected():
    advice = advise(facts("binary"))
    with pytest.raises(ValueError):
        assess_method_choice(advice, "ols", reason="\u200b\x00")
    claim = "Prespecified a linear probability model.\nReport marginal risk differences."
    assert assess_method_choice(advice, "ols", reason=claim)["reason"] == claim


@pytest.mark.parametrize(("kind", "request_family"), [
    ("binary", "glm:binomial"), ("count", "glm:poisson"), ("count", "glm:negative_binomial"),
])
def test_registered_glm_variants_retain_the_actual_family_without_an_override(kind, request_family):
    decision = assess_method_choice(advise(facts(kind)), request_family)
    assert decision["status"] == "recommended"
    assert decision["family"] == request_family


def test_clean_primary_decision_survives_existing_durable_plan_snapshot(tmp_path):
    from workbench import analysis_ledger
    decision = assess_method_choice(advise(facts("binary")), "ols", reason="The target is a risk difference.")
    snapshot = {"plan_id": "trial", "version": 1, "method_choice": decision}
    for _ in range(2):
        analysis_ledger.record_plan_event_once(tmp_path, session_id="s1", event_type="criteria_fixed",
                                               plan_snapshot=snapshot)
    [entry] = analysis_ledger.read(tmp_path)
    assert entry["plan_snapshot"]["method_choice"] == decision
    assert entry["steps"] == [] and entry["changes_data"] is False


def test_independent_source_binding_and_artifact_fields_are_mandatory_for_an_override():
    data = facts("binary")
    data["source"]["sha256"] = "bad binding"
    with pytest.raises(ValueError):
        assess_method_choice(advise(data), "ols", reason="I want a risk difference.")


def test_recommendation_exposes_only_scoped_observations_that_explain_it():
    packet = panel(treatment_timing="common", did_treat_col="exposed", did_post_col="after",
                   junk="SECRET", cluster_col="elsewhere")
    advice = advise(packet)
    assert advice["basis"] == {"kind": "panel", "entity_col": "company", "time_col": "period",
                               "outcome_type": "continuous", "treatment_timing": "common",
                               "did_treat_col": "exposed", "did_post_col": "after", "candidates_from": "design"}
    assert "SECRET" not in json.dumps(advice)
    assert "elsewhere" not in json.dumps(advice)


def test_explicit_two_period_comparison_without_a_seed_is_conditional_on_joint_support():
    data = facts(columns=["exposed", "after"])
    data.pop("model")
    data["design"] = {"comparison_intent": "two_group_two_period_did"}
    result = advise(data)
    assert result["candidates"] == [] and result["outcome"] is None
    assert result["playbook_id"] == "two_group_two_period"
    guidance = " ".join(result["needs_confirmation"])
    for term in ("descriptive", "complete cases", "four", "nonmissing", "control", "data.feature_recipe", "model.genesis", "parallel trends"):
        assert term in guidance
    assert "playbook" not in guidance and "fit_ref" not in guidance
    for term in ("changes.steps", "outcome", "group", "period",
                 "control", "treated", "pre", "post", "one city", "sampling"):
        assert term in guidance
    steps = ("operation.multi_step", "statistical.explore", "summarize", "selected_columns",
             "group_by", "group_values", "data.feature_recipe", "model.genesis")
    assert all(term in guidance for term in steps)
    assert guidance.index("statistical.explore") < guidance.index("data.feature_recipe") < guidance.index("model.genesis")
    for change in ({"design": {}}, {"design": {**data["design"], "kind": "panel"}},
                   {"dataset": {**data["dataset"], "columns": data["dataset"]["columns"][:-1]}},
                   {"dataset": {**data["dataset"], "row_count": 3}}):
        alternate = advise({**data, **change})
        assert "playbook_id" not in alternate
        assert "data.feature_recipe" not in " ".join(alternate["needs_confirmation"])


@pytest.mark.parametrize(("kind", "family", "departs", "status"), [
    ("continuous", "linear_mixed_effects", False, "outcome_type_served"),
    ("continuous", "did", False, "outcome_type_served"),
    ("continuous", "iv_2sls", False, "outcome_type_served"),
    ("continuous", "logit", True, "override"),
    ("binary", "ols", True, "override"),
    ("count", "negative_binomial", False, "recommended"),
    ("binary", "linear_mixed_effects", True, "override"),
])
def test_an_outcome_type_default_does_not_make_a_design_estimator_a_departure(kind, family, departs, status):
    """2026-12-14 (user approved): DID, IV and LMM fits were refused against the continuous default ols."""
    advice = advise(facts(kind))
    assert advice["basis"]["candidates_from"] == "outcome_type"
    assert departs_from_advice(advice, family) is departs
    reason = "Stated before fitting." if status == "override" else None
    choice = assess_method_choice(advice, family, reason=reason)
    assert choice["status"] == status and choice["family"] == family
    assert choice["candidate_families"] == families(advice)


def test_design_and_structure_advice_still_need_a_reason_to_depart():
    did = advise(panel(treatment_timing="common", did_treat_col="exposed", did_post_col="after"))
    assert did["basis"]["candidates_from"] == "design" and departs_from_advice(did, "ols")
    structure = advise(panel())
    assert structure["basis"]["candidates_from"] == "structure"
    assert families(structure) == ["panel_ols"] and departs_from_advice(structure, "ols")
