"""Presentation policies for persisted model result types, including legacy aliases.

Result aliases are deliberately distinct from executable workflow families. These
policies preserve the historical report and claim semantics of those results.
"""
from dataclasses import dataclass
from decimal import Decimal
from math import exp, isfinite
from sys import float_info
from typing import Any, Callable, Mapping

SummaryBuilder = Callable[[Mapping[str, Any], Any, str | None, int], str]


def _ols_summary(result, decision, exposure, n):
    if decision is not None and decision.reason is not None:
        variant = decision.reason.chosen_params.get("variant", decision.selected)
    elif decision is not None:
        variant = decision.selected
    else:
        variant = "HC1"
    return f"OLS ({variant}, n={n})"


def _logit_summary(result, decision, exposure, n):
    return f"Logit (n={n})"


def _poisson_summary(result, decision, exposure, n):
    return f"Poisson (n={n})"


def _rate_summary(result, decision, exposure, n):
    exposure = result.get("exposure_col") or exposure
    return f"Poisson rate (exposure={exposure}, n={n})" if exposure else f"Poisson (n={n})"


def _lmm_coefficient_view(run_root, model_id):
    from ...services.lmm_coefficients import _lmm_published_results

    return next((view for view in _lmm_published_results(run_root)
                 if view.get("model_id") == model_id), None)


@dataclass(frozen=True)
class ResultPresentation:
    label: str | None = None
    diagnostic_family: str | None = None
    diagnostic_family_field: str | None = None
    coefficient_interpretation: str = "difference"
    rare_event_check: bool = False
    summary: SummaryBuilder | None = None
    uses_exposure: bool = False
    uses_clusters: bool = False
    coefficient_view: Callable | None = None
    legacy_linear_fit: bool = False
    counts_units: bool = False
    aggregate_label: str | None = None
    treatment_term: str | None = None
    constant_term: str | None = "Intercept"


RESULT_PRESENTATIONS = {
    "linear_mixed_effects": ResultPresentation(coefficient_view=_lmm_coefficient_view),
    "ols": ResultPresentation("OLS", "ols", summary=_ols_summary),
    "ols_robust": ResultPresentation("OLS (robust SE)", "ols", summary=_ols_summary),
    "ols_clustered": ResultPresentation(uses_clusters=True),
    "ols_hac": ResultPresentation("OLS (Newey-West SE)", "ols", summary=_ols_summary),
    "fixed_effects": ResultPresentation(diagnostic_family="ols"),
    "panel_ols": ResultPresentation("Panel OLS", "ols"),
    "did": ResultPresentation(treatment_term="_did_D"),
    "cs_did": ResultPresentation(counts_units=True, aggregate_label="average treatment effect on the treated (ATT)"),
    "sa_did": ResultPresentation(counts_units=True, aggregate_label="average treatment effect on the treated (ATT)"),
    "dcdh": ResultPresentation(counts_units=True, aggregate_label="switcher-weighted treatment effect (experimental)"),
    "glm": ResultPresentation(diagnostic_family_field="glm_family"),
    "logit": ResultPresentation("Logit", coefficient_interpretation="log_odds", rare_event_check=True, summary=_logit_summary,
                                legacy_linear_fit=True),
    "probit": ResultPresentation(legacy_linear_fit=True),
    "poisson": ResultPresentation("Poisson", coefficient_interpretation="log_count", summary=_poisson_summary,
                                  legacy_linear_fit=True),
    "negative_binomial": ResultPresentation(legacy_linear_fit=True),
    "poisson_rate": ResultPresentation("Poisson (rate model)", "poisson", coefficient_interpretation="log_count", summary=_rate_summary, uses_exposure=True),
    "ordinal_logit": ResultPresentation("Ordinal logit", constant_term=None),
    "multinomial_logit": ResultPresentation("Multinomial logit", constant_term=None),
    "survival_cox": ResultPresentation("Survival / Cox", constant_term=None),
    "quantile_regression": ResultPresentation("Quantile regression", constant_term="const"),
}
_DEFAULT = ResultPresentation()


def result_presentation(model_type: str) -> ResultPresentation:
    return RESULT_PRESENTATIONS.get(model_type, _DEFAULT)


def reported_label(result):
    version = result.get("fit_policy_version")
    if type(version) is int and version >= 5 and result.get("outcome_levels") and "outcome.ordinal" in prediction_traits(result):
        return {"logit": "Ordinal logistic regression", "probit": "Ordinal probit regression"}.get(result.get("link"))
    return None


def parameter_roles(result, version=None, *, comparison=False):
    """Use explicit fitted roles or the declared structure of a versioned coefficient packet."""
    version = result.get("fit_policy_version", version)
    rows = result.get("coefficients")
    if not isinstance(rows, Mapping):
        return {}
    if type(version) is not int or version < 5:
        if comparison and result_presentation(result.get("model_type")).aggregate_label:
            return dict.fromkeys(rows, "aggregate")
        return {}
    roles = result.get("coefficient_roles")
    if isinstance(roles, Mapping):
        known = ("slope", "intercept", "cut_point", "log_spacing", "treatment_contrast", "aggregate")
        return {term: roles[term] if roles.get(term) in known else "unverified" for term in rows}
    policy = result_presentation(result.get("model_type"))
    if policy.aggregate_label:
        return dict.fromkeys(rows, "aggregate")
    if policy.treatment_term:
        return {key: "treatment_contrast" if key == policy.treatment_term else
                "intercept" if key == "Intercept" else "slope" for key in rows}
    levels = result.get("outcome_levels")
    if isinstance(levels, list) and "outcome.ordinal" in prediction_traits(result):
        from .result_versions import VERSIONS_KEY

        receipt = result.get(VERSIONS_KEY)
        method = result.get("method_version", 1)
        if isinstance(receipt, Mapping):
            method = receipt.get("method_version", method)
        cuts = {f"{a}/{b}": "log_spacing" if i and method == 1 else "cut_point"
                for i, (a, b) in enumerate(zip(levels, levels[1:]))}
        return {term: cuts.get(term, "slope") for term in rows}
    if result.get("intercept") is True and isinstance(result.get("x_columns"), list):
        return {key: "intercept" if key == "Intercept" else "slope" for key in rows}
    return {}


def coefficient_scale_label(scale, exposure=None):
    return {"log_count": "log rate" if exposure else "log expected count", "log_odds": "log-odds",
            "probit_index": "probit index", "ordered_log_odds": "cumulative log-odds of a higher category",
            "ordered_probit": "ordered probit index"}.get(scale) if isinstance(scale, str) else None


def fitted_constant(model):
    """The term that is the model's constant, for a saved result that records no role for it."""
    rows = model.get("coefficients")
    term = result_presentation(model.get("model_type")).constant_term
    return term if model.get("intercept") is not False and isinstance(rows, Mapping) and term in rows else None


def parameter_key(term, role, model):
    if not role and term == fitted_constant(model):
        role = "intercept"
    if role == "aggregate":
        return term, result_presentation(model.get("model_type")).aggregate_label or role
    return term, role if role != "slope" else ""


def parameter_label(label, role, model=None):
    if role == "aggregate" and model and (target := result_presentation(model.get("model_type")).aggregate_label):
        return target[:1].upper() + target[1:]
    prefix = {"cut_point": "Cut point", "log_spacing": "Log spacing", "treatment_contrast": "Treatment contrast",
              "aggregate": "Aggregate", "unverified": "Unverified role"}.get(role)
    return f"{prefix} · {label}" if prefix else label


def tail_fields(row, key="p_value"):
    """Derive bounded display text only from a consistent machine-range receipt."""
    raw = row.get(key)
    logged = row.get("log_" + key)
    if key in row and type(logged) in (int, float) and -float_info.max <= logged < 0:
        value = exp(logged)
        if value < float_info.min and (value or None) == raw:
            display = f"{Decimal(str(logged)).exp():.6e}" if value else "< 5e-324"
            return {key: raw, "log_" + key: logged, key + "_display": display}
    return {}


def checked_probability(row, key="p_value"):
    """A probability or its verified upper bound, never a caller's display string."""
    raw = row.get(key)
    if "log_" + key in row:
        fields = tail_fields(row, key)
        if not fields or raw is None:
            return fields.get(key + "_display")
    if type(raw) in (float, int) and 0 <= raw <= 1:
        return raw
    return None


def comparison_probability(row):
    if "log_p_value" in row and tail_fields(row):
        return Decimal(str(row["log_p_value"])).exp() or None
    return row.get("p_value")


def coefficient_cell(result, term, values):
    """Keep the bounds on a ratio separate from the bounds on its coefficient."""
    cell = dict(values)
    odds = result.get("odds_ratios")
    entry = odds.get(term) if isinstance(odds, Mapping) else None
    if isinstance(entry, Mapping) and entry.get("ratio_unit") == 1 and result.get("coefficient_scale") == "log_odds":
        cell.update(odds_ratio=entry.get("odds_ratio"), odds_ratio_ci_lower=entry.get("ci_lower"),
                    odds_ratio_ci_upper=entry.get("ci_upper"), ratio_unit=entry["ratio_unit"])
    return cell


def average_derivative(result, row):
    """dy/dx is the average derivative with respect to a fitted design column."""
    version = result.get("fit_policy_version")
    if (type(version) is not int or version < 5 or not isinstance(row, Mapping)
            or result.get("marginal_effects_basis") != "average_marginal_effect"):
        return None
    term = row.get("term")
    roles = result.get("coefficient_roles")
    if not isinstance(term, str) or not isinstance(roles, Mapping) or roles.get(term) != "slope":
        return None
    scale = result.get("coefficient_scale")
    if scale in ("log_odds", "probit_index"):
        target = "probability"
    elif scale == "log_count":
        target = "rate per unit of exposure" if result.get("exposure_col") else "expected count"
    else:
        return None
    names = {"estimate": "dy/dx", "std_error": "Std. Err.", "p_value": "Pr(>|z|)",
             "ci_lower": "Conf. Int. Low", "ci_upper": "Cont. Int. Hi."}
    values = {field: row.get(name) for field, name in names.items()}
    if not all(type(x) in (int, float) and isfinite(x) for x in values.values()):
        return None
    if values["ci_lower"] > values["ci_upper"] or values["std_error"] < 0 or not 0 <= values["p_value"] <= 1:
        return None
    return dict(values, term=term, basis="average_derivative", target=target)


def prediction_declaration(result, fallback=""):
    from .result_envelope_registry import declaration_for

    model = result.get("model_type") or fallback
    detail = result_presentation(model).diagnostic_family_field
    family = result.get("kernel_family") or (f"{model}:{result[detail]}" if detail and result.get(detail) else model)
    return declaration_for(family)


def prediction_traits(result, fallback="") -> frozenset[str]:
    declaration = prediction_declaration(result, fallback)
    return declaration.traits if declaration else frozenset()


def legacy_linear_fit(result) -> bool:
    return ("fitted_values_scale" not in result and result.get("engine") == "statsmodels"
            and result.get("alpha_estimated") is not False
            and result_presentation(result.get("model_type")).legacy_linear_fit
            and ("fitted_values" in result or "fitted_values_preview" in result))


def fitted_value_label(result, default="Fitted values") -> str:
    if legacy_linear_fit(result):
        return "Linear predictor (legacy)"
    traits = prediction_traits(result)
    if "outcome.binary" in traits:
        return "Predicted probability"
    if "outcome.count" in traits:
        return "Expected count"
    return default


def diagnostic_family(result: Mapping[str, Any]) -> str:
    """The presentation's own family, else the family its result envelope declares for this result type."""
    from .result_envelope_registry import declaration_for

    model_type = result.get("model_type", "ols")
    policy = result_presentation(model_type)
    if policy.diagnostic_family_field:
        return str(result.get(policy.diagnostic_family_field) or model_type)
    if policy.diagnostic_family:
        return policy.diagnostic_family
    declaration = declaration_for(model_type)
    return declaration.family if declaration is not None else str(model_type)


def poisson_dispersion(
    model_id: str, result: Mapping[str, Any], diagnostics: Mapping[str, Mapping[str, Any]],
) -> Mapping[str, Any]:
    """Select the primary fitted model's own Poisson diagnostic packet."""
    if diagnostic_family(result) != "poisson":
        return {}
    packet = diagnostics.get(model_id, {})
    if packet.get("model_id") != model_id:
        return {}
    dispersion = packet.get("overdispersion")
    return dispersion if isinstance(dispersion, Mapping) else {}


def sample_counts(result):
    n = result.get("nobs")
    if type(n) not in (int, float) or not 0 < n < 10**15 or int(n) != n:
        return {}
    counts = {"n_observations": int(n)}
    if result.get("nobs_basis") == "units":
        counts["n_units"] = int(n)
        rows = result.get("n_rows")
        if type(rows) is int and n <= rows < 10**15:
            counts["n_rows"] = rows
    return counts


def sample_basis(result):
    basis = result.get("nobs_basis")
    if basis in ("units", "rows"):
        return basis
    family = result.get("model_type")
    if basis is not None or (isinstance(family, str) and result_presentation(family).counts_units):
        return "unknown"
    return "rows"


def sample_metadata(result, *, explicit=False):
    basis = sample_basis(result)
    if basis == "rows" and not explicit:
        return {}
    metadata = {"nobs_basis": basis}
    if basis == "units" and (rows := sample_counts(result).get("n_rows")):
        metadata["n_rows"] = rows
    return metadata


def sample_label(counts, *, grouped=False):
    n = counts.get("n_observations")
    if not n:
        return "n unavailable"
    label = f"n={n:,}" if grouped else f"n={n}"
    if "n_units" in counts:
        label += " units"
        if "n_rows" in counts:
            label += f", {counts['n_rows']} rows"
    return label


def model_summary(model_type, result, *, robust_se_dp, exposure_col, fallback_n):
    counts = sample_counts(result)
    n = counts.get("n_observations", fallback_n)
    builder = result_presentation(model_type).summary
    if builder and "n_units" not in counts:
        return builder(result, robust_se_dp, exposure_col, n)
    return f"{reported_label(result) or model_type} ({sample_label(counts)})" if counts else None
