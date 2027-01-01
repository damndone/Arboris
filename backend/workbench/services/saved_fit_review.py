"""Show what the saved fit establishes and what still needs checking, without refitting."""
from __future__ import annotations

from collections.abc import Mapping
from itertools import islice

from ..contracts.model.presentation import prediction_declaration, result_presentation, sample_basis
from ..contracts.model.result_versions import FIT_POLICY_KEY
from ..survey.domain import domain_expression
from .server_run_artifacts import read_registered_json


def _object(value):
    return value if isinstance(value, Mapping) else {}


def _rows(value):
    return value if isinstance(value, list) else []


def _labels(names):
    labels = islice((n.strip()[:64] for n in names if isinstance(n, str) and n.strip()), 4)
    return ", ".join(labels)


def _record(root, name, kind):
    record = read_registered_json(root, name)
    return _object(record[2]) if record and record[0] == kind else {}


def _design_reviews(model, form, traits):
    design = _object(model.get("survey_design"))
    requested = {"weight_column": "sampling_weight", "strata_column": "survey_strata_col", "psu_column": "survey_psu_col"}
    missing = _labels(form.get(key) for field, key in requested.items() if design.get(field) != form.get(key))
    if missing:
        yield "survey", (f"The fit does not document the requested survey columns ({missing}). "
                         "Verify the design before using estimates or standard errors.")
    if expression := form.get("survey_subpop"):
        try:
            domain_expression(expression, lambda *args: None, lambda *args: None, lambda value: None)
        except (ValueError, RecursionError):
            yield "subpopulation", ("This saved subpopulation expression cannot be rerun safely. "
                                    "Recreate it from column comparisons in a new analysis.")
    evidence = _object(model.get("covariance_evidence"))
    covariance = evidence.get("covariance") or model.get("covariance")
    grouped = (covariance == "clustered" or model.get("covariance_estimator") == "cluster"
               or not covariance and result_presentation(model["model_type"]).uses_clusters)
    if form.get("covariance") == "clustered":
        expected = form.get("entity_col") or _object(form.get("model_options")).get("cluster_col")
        actual = evidence.get("cluster_variable") or model.get("entity_col")
        if not grouped or expected and actual != expected:
            label = _labels([expected]) or "the requested groups"
            yield "covariance", f"Clustering by {label} is unconfirmed. Verify the group, cluster count and standard errors."
    elif not form and not covariance and "method.least_squares" in traits:
        yield "variance_record", "The request is missing. If clustering was intended, verify the grouping and standard errors."
    if grouped and (evidence.get("use_t") is False or evidence.get("inference_distribution") == "normal"):
        yield "reference", "Clustering used a normal reference. Check inference with the appropriate cluster degrees of freedom."
    if grouped or design or "design.panel" in traits:
        yield "intervals", ("Check plotted intervals against the saved table. "
                            "Keep pointwise limits separate from simultaneous bands.")


def _rank_review(root, model, profile):
    key = model["model_id"]
    report = _record(root, f"checks_{key}", "model_checks")
    if report.get("model_id") == key and report.get("model_type") == model["model_type"]:
        for check in _rows(report.get("checks")):
            if _object(check).get("check_id") != "collinearity.gvif" or check.get("status") != "fails":
                continue
            evidence = _object(check.get("evidence"))
            names = _labels(_rows(evidence.get("constant_columns")) + _rows(evidence.get("perfectly_collinear_terms")))
            if names:
                return "rank", (f"Saved checks flag constant or dependent terms ({names}). "
                                "Verify the estimation sample and refit with independent predictors before using these results.")
    coefficients = _object(model.get("coefficients"))
    unsupported = _labels(t for t, row in coefficients.items() if _object(row).get("std_error") == 0
                          and row.get("estimate") == 0 and not row.get("omitted"))
    if unsupported:
        return "support", f"Zero estimates and standard errors for {unsupported}. Verify category support on the fitted rows."
    columns = _object(profile.get("columns"))
    correlations = _object(profile.get("correlations"))
    active = {term for term in coefficients if term in columns}
    names = []
    for term in coefficients:
        if term not in active:
            continue
        if _object(columns[term]).get("unique_count") == 1:
            names = [term]
            break
        related = _object(correlations.get(term))
        other = next((t for t, value in related.items() if t in active and t != term and value in (-1, 1)), None)
        if other:
            names = [term, other]
            break
    if names:
        return "profile", (f"The data profile suggests constant or dependent columns ({_labels(names)}). "
                           "Verify their independence on the actual estimation rows.")
    return None


def _reading_reviews(model, declaration):
    traits = declaration.traits
    policy = result_presentation(model["model_type"])
    if model.get("nobs") is not None and sample_basis(model) == "unknown":
        yield "sample_basis", ("The sample count has no verified basis. Check the number of distinct units "
                               "and rows before comparing models.")
    ratios = _object(model.get("irr"))
    rescaled = _labels(t for t, v in ratios.items() if _object(v).get("irr_rescale_hint"))
    if rescaled:
        yield "ratio_unit", (f"Ratios for {rescaled} were rescaled. Check the estimates and both limits "
                             "using the same one-unit change.")
    if "outcome.binary" in traits:
        if declaration.inverse_link == "probit" and model.get("odds_ratios"):
            yield "odds", "Probit coefficients cannot be exponentiated into odds ratios. Use predicted probabilities."
        yield "interpretation", "Read the coefficient on its link scale. Use predicted probabilities for a probability change."
    elif policy.uses_exposure:
        yield "interpretation", ("Read slopes on the log rate scale. Check any marginal effect as a rate per unit "
                                 "of exposure before interpreting it as a change in total counts.")
    elif "outcome.count" in traits:
        yield "interpretation", "Read log-link slopes on the log count scale. Exclude dispersion from count ratios."
    elif "outcome.ordinal" in traits:
        link = _labels([model.get("link")]) or "unrecorded"
        yield "interpretation", (f"The recorded link is {link}. Earlier headings or equations may assume logit. "
                                 "Check the cut points separately from the slopes.")
    elif policy.aggregate_label:
        yield "interpretation", f"Interpret the summary as the {policy.aggregate_label}, not a predictor."
    elif policy.treatment_term:
        yield "interpretation", "Interpret the treatment contrast separately from the ordinary predictors."
    if model.get("bic") is not None and (policy.uses_exposure or model.get("glm_family")):
        advice = ("For proportions, verify the number of trials before likelihood tests."
                  if "outcome.binary" in traits else "Avoid likelihood tests for fractional counts.")
        if policy.uses_exposure:
            advice = "Recheck standard errors at the final estimates."
        yield "likelihood", f"Verify BIC on the full likelihood before comparing models. {advice}"


def review_saved_fits(root, models, inputs):
    """Attach a separate, bounded review to each eligible in-memory result."""
    form = _object(_object(inputs).get("form"))
    profile = None
    for model in models:
        model.pop("fit_review", None)
        version = model.get(FIT_POLICY_KEY, form.get(FIT_POLICY_KEY))
        if type(version) is int and version >= 5:
            continue
        if not model.get("model_id") or not isinstance(model.get("model_type"), str) or not model.get("coefficients"):
            continue
        declaration = prediction_declaration(model)
        if not declaration:
            continue
        if profile is None:
            profile = _record(root, "data_profile", "profile")
            log = _record(root, "cleaning_actions", "metadata")
            removed = sum(n for item in _rows(log.get("actions")) if _object(item).get("action") == "drop_duplicate_rows"
                          and type(n := item.get("rows_dropped")) is int and n > 0)
        if not profile and not log and not form and sample_basis(model) != "unknown":
            continue
        findings = {}
        if removed:
            findings["duplicates"] = (f"Cleaning removed {removed} duplicate rows. Verify record IDs and the original "
                                      "row count before treating identical rows as duplicates.")
        if "design.linear_predictor" in declaration.traits:
            if risk := _rank_review(root, model, profile):
                findings[risk[0]] = risk[1]
        findings.update(_design_reviews(model, form, declaration.traits))
        findings.update(_reading_reviews(model, declaration))
        if findings:
            model["fit_review"] = [{"code": key, "message": message} for key, message in findings.items()]
