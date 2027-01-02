"""Descriptions of recorded estimates for the summary, HTML and claims."""
from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from math import isfinite

from ..contracts.model.presentation import (
    average_derivative, comparison_probability, coefficient_scale_label, fitted_constant, parameter_roles, prediction_traits, reported_label, result_presentation,
)
from ..contracts.model.result_versions import fit_policy
from ..formula_terms import interaction_factors, treatment_level


def significance_label(p: float | None) -> str:
    if p is None:
        return "not reported"
    if p < 0.01:
        return "significant at the 1% level"
    if p < 0.05:
        return "significant at the 5% level"
    if p < 0.10:
        return "marginally significant"
    return "not statistically significant at conventional levels"


def _signed(value):
    return f"{value:+.6g}" if 0 < abs(value) < .001 else f"{value:+.4f}"


def _slope(result, term, scale, value, additive):
    category = treatment_level(term) if term not in (result.get("x_columns") or ()) else None
    subject = f"{category[0]} = {category[1]} versus the fitted reference category" if category else term
    count = "rate" if result.get("exposure_col") else "expected count"
    label = coefficient_scale_label(scale, result.get("exposure_col"))
    if not label:
        return f"The fitted coefficient for {subject} is {value}."
    if not additive:
        return f"The coefficient for {subject} on the {label} scale is {value}. Interpret related terms jointly."
    comparison = subject if category else f"a one-unit increase in {subject}"
    sentence = f"Holding the other predictors fixed, {comparison} corresponds to a change of {value} in the {label}."
    if scale == "log_count":
        entry = result.get("irr", {}).get(term, {})
        ratio = entry.get("irr")
        if entry.get("ratio_unit") == 1 and type(ratio) in (float, int) and isfinite(ratio) and ratio > 0:
            formatted = f"{ratio:.6f}" if 0.001 <= ratio < 1000 else f"{ratio:.6g}"
            if formatted == "1.000000" and ratio != 1:
                formatted = f"{ratio:.12g}"
            sentence += f" The {count} ratio is {formatted}."
    if scale == "probit_index":
        sentence += " Use predicted probabilities for a probability difference."
    return sentence


def presented_result(result, inputs):
    """Add roles to a new result's display without modifying the recorded packet."""
    form = inputs.get("form") if isinstance(inputs, Mapping) else None
    version = result.get("fit_policy_version", form.get("fit_policy_version") if isinstance(form, Mapping) else None)
    presentation = result_presentation(result.get("model_type"))
    if label := presentation.aggregate_label:
        result = {**result, "aggregate_label": label[:1].upper() + label[1:]}
    if constant := fitted_constant(result):
        result = {**result, "constant_term": constant}
    if type(version) is not int or version < 5:
        return result
    if result.get("coefficient_roles"):
        effects = result.get("marginal_effects")
        if isinstance(effects, list):
            rows = [cell for row in effects if (cell := average_derivative(result, row))]
            if rows:
                return {**result, "average_derivatives": rows}
        return result
    roles = parameter_roles(result, version)
    if not roles:
        return result
    shown = {**result, "coefficient_roles": roles, "fit_policy_version": version}
    if label := reported_label(shown):
        shown.update(model_label=label, coefficient_scale=_ordered_scale(result))
    return shown


def _ordered_scale(result):
    return {"logit": "ordered_log_odds", "probit": "ordered_probit"}.get(result.get("link"))


def coefficient_readings(result):
    """A response change requires an identity link or an actual response-scale contrast."""
    version = result.get("fit_policy_version", fit_policy())
    if type(version) is not int or version < 5 or not result.get("model_type"):
        return {}
    traits = prediction_traits(result)
    policy = result_presentation(result["model_type"])
    scale = result.get("coefficient_scale")
    coefficients = result.get("coefficients")
    if not isinstance(coefficients, Mapping):
        return {}
    roles = parameter_roles(result, version)
    levels = result.get("outcome_levels") or []
    boundaries = {}
    if "outcome.ordinal" in traits:
        scale = _ordered_scale(result)
        boundaries = {f"{a}/{b}": (a, b) for a, b in zip(levels, levels[1:])}
    additive = not any(len(interaction_factors(name)) > 1 for name in coefficients)
    readings = {}
    for term, row in coefficients.items():
        number = row.get("estimate") if isinstance(row, Mapping) else None
        if type(number) not in (int, float) or not isfinite(number):
            continue
        value = _signed(number)
        role = roles.get(term, "slope")
        if role == "intercept":
            continue
        if role == "unverified":
            text = f"The role of {term} is unverified. Check the saved specification before interpreting its coefficient."
        elif term in boundaries:
            left, right = boundaries[term]
            if role == "log_spacing":
                text = f"The log distance from the preceding cut point to {term} is {value}."
            else:
                role = "cut_point"
                text = f"The cut point between categories {left} and {right} is {value}."
        elif policy.aggregate_label:
            role = "aggregate"
            text = f"The estimated {policy.aggregate_label} is {value}."
        elif term == policy.treatment_term:
            role = "treatment_contrast"
            text = f"The estimated treatment contrast with unit and time effects is {value}."
        elif policy.treatment_term:
            if term == "Intercept":
                continue
            text = f"The fitted coefficient for {term} with unit and time effects is {value}."
        elif "method.least_squares" in traits and not scale:
            continue
        else:
            text = _slope(result, term, scale, value, additive)
        p = comparison_probability(row)
        if type(p) in (int, float, Decimal) and 0 <= p <= 1:
            text += f" The estimate is {significance_label(p)}."
        readings[term] = {"parameter_role": role, "coefficient_scale": scale or "coefficient",
                          "interpretation_text": text}
    return readings
