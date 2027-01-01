"""The request schema of each P7 operation: its bindings, options and their shapes.

Data only. p7_pack_registry owns the schema type and checks these cover every declared operation.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from workbench.contracts.common.field_semantics import CONFIDENCE, SIGNIFICANCE
from workbench.contracts.model.glm_extensions import GLM_EXTENSION_OPERATION_IDS
from workbench.contracts.model.multiple_comparisons import MULTIPLE_COMPARISONS_OPERATION_IDS
from workbench.contracts.model.repeated_measures_anova import REPEATED_MEASURES_ANOVA_OPERATION_IDS
from workbench.contracts.model.spatial_statistics import SPATIAL_STATISTICS_OPERATION_IDS


REQUIRED_BINDING_GUIDANCE = {
    "covariates": "Needs adjustment variables. For a requested unadjusted regression use compose with "
                  "model.<family>, outcome and predictors. Never add controls to pass validation.",
}


def declare_request_schemas(register: Callable[..., None], request_schema: Callable[..., Any]) -> None:
    def add(operations, bindings=(), **fields):
        names = (operations,) if isinstance(operations, str) else operations
        register(names, request_schema(bindings, **fields))

    _estimation(add)
    _treatment(add)
    _synthesis(add)
    _diagnostics(add)
    _multivariate(add)
    _nonparametric(add)
    _design_and_prediction(add)
    _survival_and_controls(add)
    _time_series(add)


def _estimation(add: Callable[..., None]) -> None:
    add(
        "categorical.cramers_v", ("row", "column"),
        required_options=("correction",),
        option_shapes={"correction": "boolean"},
    )
    add(
        "categorical.mcnemar", ("row", "column"),
        required_options=("exact", "correction"),
        option_shapes={"exact": "boolean", "correction": "boolean"},
    )
    add(
        GLM_EXTENSION_OPERATION_IDS, ("outcome", "predictors"),
        binding_shapes={"outcome": "column", "predictors": "columns"},
        option_shapes={"maxiter": "integer"},
    )
    model = {"outcome": "column", "exog": "columns", "endog": "columns", "instruments": "columns"}
    add(
        "iv.gmm", tuple(model), binding_shapes=model, nullable_options=("intercept_column",),
        option_shapes={
            "estimator": "string",
            "covariance_method": "string",
            "center_moments": "boolean",
            "confidence_level": "number",
            "intercept": "boolean",
            "intercept_column": "string",
        },
        option_levels={"confidence_level": CONFIDENCE},
    )
    add(
        "iv.weak_instruments", tuple(model), binding_shapes=model, nullable_options=("intercept_column",),
        option_shapes={"intercept": "boolean", "intercept_column": "string"},
    )


def _treatment(add: Callable[..., None]) -> None:
    add(
        "treatment_effects.estimate", ("treatment", "outcome", "covariates"),
        binding_shapes={"treatment": "column", "outcome": "column", "covariates": "columns"},
        required_options=("estimand",), nullable_options=("trim", "bootstrap_replications", "seed"),
        option_shapes={
            "estimand": "string",
            "method": "string",
            "trim": "number",
            "bootstrap_replications": "integer",
            "seed": "integer",
        },
    )
    balance = {"balance_threshold": "number", "missing_policy": "string"}
    match = {
        "propensity_policy": "object",
        "matching_geometry_policy": "string",
        "support_distance_policy": "string",
        "ratio": "integer",
        "caliper": "number",
        "replacement": "boolean",
        "tie_policy": "string",
        "common_support_policy": "string",
        "unmatched_policy": "string",
        **balance,
    }
    add(
        "matching.att", ("treatment", "outcome", "covariates"),
        binding_shapes={"treatment": "column", "outcome": "column", "id": "column", "covariates": "columns"},
        required_options=tuple(match), option_shapes=match,
    )
    add(
        "matching.balance", ("treatment", "covariates"),
        binding_shapes={"treatment": "column", "id": "column", "covariates": "columns"},
        required_options=tuple(balance), option_shapes={**balance, "matched_pairs": "array"},
        nullable_options=("matched_pairs",),
    )


def _synthesis(add: Callable[..., None]) -> None:
    add(
        "meta.combine", ("study_id", "effect", "variance"),
        nullable_options=("use_t", "max_leave_one_out", "continuity_correction", "zero_correction"),
        required_options=("effect_measure", "method", "alpha"),
        option_shapes={
            "effect_measure": "string",
            "method": "string",
            "alpha": "number",
            "ci_method": "string",
            "use_t": "boolean",
            "leave_one_out": "boolean",
            "max_leave_one_out": "integer",
            "continuity_correction": "number",
            "zero_correction": "number",
        },
        option_levels={"alpha": SIGNIFICANCE},
    )
    add(
        "meta.effect_size", ("study_id", "effect", "variance"),
        nullable_options=("continuity_correction", "zero_correction"),
        required_options=("effect_measure", "alpha"),
        option_shapes={
            "effect_measure": "string",
            "alpha": "number",
            "continuity_correction": "number",
            "zero_correction": "number",
        },
        option_levels={"alpha": SIGNIFICANCE},
    )
    add("missingness.profile")
    add(
        "missing_data.rubin_pool",
        required_options=("model_results",), nullable_options=("complete_data_degrees_of_freedom",),
        option_shapes={
            "model_results": "array",
            "alpha": "number",
            "null_value": "number",
            "complete_data_degrees_of_freedom": "number",
        },
        option_levels={"alpha": SIGNIFICANCE},
    )


def _diagnostics(add: Callable[..., None]) -> None:
    common = {"intercept": "boolean", "intercept_column": "nullable_string", "model_metadata": "object"}
    bounded = dict(option_shapes={**common, "max_output_rows": "integer"}, nullable_options=("max_output_rows",))
    add("diagnostics.vif", ("design",), binding_shapes={"design": "columns"}, **bounded)
    regression = {"response": "column", "design": "columns"}
    add(
        ("diagnostics.breusch_pagan", "diagnostics.white"), tuple(regression),
        binding_shapes=regression, option_shapes=common,
    )
    add(
        "diagnostics.breusch_godfrey", tuple(regression),
        binding_shapes=regression, required_options=("lag", "time_order"),
        option_shapes={**common, "lag": "integer", "time_order": "string"},
    )
    add(
        "diagnostics.reset", tuple(regression),
        binding_shapes=regression, required_options=("reset_powers",),
        option_shapes={**common, "reset_powers": "array"},
    )
    add("diagnostics.influence", tuple(regression), binding_shapes=regression, **bounded)


def _multivariate(add: Callable[..., None]) -> None:
    add(
        MULTIPLE_COMPARISONS_OPERATION_IDS, ("group", "value"),
        option_shapes={"alpha": "number", "fit_policy_version": "integer"},
        option_levels={"alpha": SIGNIFICANCE},
    )
    add(
        "multivariate.pca", ("columns",),
        nullable_options=("n_components", "variance_threshold", "include_scores"),
        binding_shapes={"columns": "columns"},
        option_shapes={
            "matrix": "string",
            "component_selection": "string",
            "n_components": "integer",
            "variance_threshold": "number",
            "include_scores": "boolean",
            "max_score_rows": "integer",
            "missing_policy": "string",
        },
    )
    add(
        "multivariate.efa", ("columns",),
        binding_shapes={"columns": "columns"},
        required_options=(
            "n_factors",
            "extraction",
            "rotation",
            "kmo_threshold",
            "bartlett_alpha",
        ),
        option_shapes={
            "n_factors": "integer",
            "extraction": "string",
            "rotation": "string",
            "kmo_threshold": "number",
            "bartlett_alpha": "number",
            "missing_policy": "string",
        },
        option_levels={"bartlett_alpha": SIGNIFICANCE},
    )
    add(
        "multivariate.cronbach_alpha", ("columns",), nullable_options=("reverse_scored", "reverse_bounds"),
        binding_shapes={"columns": "columns"},
        option_shapes={
            "reverse_scored": "array",
            "reverse_bounds": "object",
            "missing_policy": "string",
        },
    )
    add(
        "multivariate.clustering", ("columns",),
        binding_shapes={"columns": "columns"},
        required_options=("algorithm", "standardization", "selection"),
        nullable_options=("n_clusters", "candidate_ks", "random_state", "include_assignments"),
        option_shapes={
            "algorithm": "string",
            "standardization": "string",
            "selection": "string",
            "n_clusters": "integer",
            "candidate_ks": "array",
            "random_state": "integer",
            "linkage": "string",
            "metric": "string",
            "max_iter": "integer",
            "tol": "number",
            "include_assignments": "boolean",
            "max_assignment_rows": "integer",
            "missing_policy": "string",
        },
    )
    add(
        "multivariate.mca", ("columns",),
        binding_shapes={"columns": "columns"},
        option_shapes={
            "n_dimensions": "integer",
            "missing_policy": "string",
        },
    )
    add(
        "multivariate.discriminant", ("features", "target"),
        binding_shapes={"features": "columns", "target": "column"},
        required_options=("method", "prior_policy", "regularization", "evaluation"),
        nullable_options=("priors", "test_size", "random_state", "include_predictions"),
        option_shapes={
            "method": "string",
            "prior_policy": "string",
            "regularization": "number",
            "evaluation": "string",
            "priors": "object",
            "test_size": "number",
            "random_state": "integer",
            "include_predictions": "boolean",
            "max_prediction_rows": "integer",
            "missing_policy": "string",
        },
    )
    add("multivariate.correspondence", ("row", "column"), option_shapes={"n_dimensions": "integer"})
    add(
        "multivariate.manova", ("responses", "factors"),
        optional_bindings=("covariates",),
        binding_shapes={
            "responses": "columns",
            "factors": "columns",
            "covariates": "columns",
        },
        required_options=("interaction_terms", "intercept", "missing_policy"),
        option_shapes={
            "interaction_terms": "array",
            "intercept": "boolean",
            "missing_policy": "string",
            "max_retained_positions": "integer",
        },
    )


def _nonparametric(add: Callable[..., None]) -> None:
    usual = {"missing_policy": "string", "alpha": "number"}
    levels = {"alpha": SIGNIFICANCE}
    ranks = {**usual, "fit_policy_version": "integer"}
    pair = {"alternative": "string", "method": "string"}
    add(
        "nonparametric.mann_whitney", ("x", "y"), nullable_options=("n_resamples", "seed"),
        option_shapes={**ranks, **pair, "n_resamples": "integer", "seed": "integer"},
        option_levels=levels,
    )
    add(
        "nonparametric.wilcoxon_signed_rank", ("x", "y"),
        option_shapes={**pair, "zero_method": "string", **ranks}, option_levels=levels,
    )
    add("nonparametric.spearman", ("x", "y"), option_shapes=ranks, option_levels=levels)
    add("nonparametric.kendall", ("x", "y"), option_shapes={"variant": "string", **ranks}, option_levels=levels)
    add(
        "nonparametric.kruskal_wallis", ("group", "value"),
        option_shapes={"method": "string", **ranks}, option_levels=levels,
    )
    add(
        "nonparametric.friedman", ("columns",), binding_shapes={"columns": "columns"},
        option_shapes={"method": "string", "alpha": "number", "fit_policy_version": "integer"}, option_levels=levels,
    )
    add(
        "nonparametric.robust_summary", ("values",),
        option_shapes={"trim_fraction": "number", "winsor_fraction": "number", **usual}, option_levels=levels,
    )


def _design_and_prediction(add: Callable[..., None]) -> None:
    add(
        "power_analysis.solve",
        required_options=("design", "solve_for"),
        option_shapes={"design": "string", "solve_for": "string"},
    )
    add(
        "power_analysis.sensitivity_grid",
        required_options=("design", "solve_for", "axes"),
        option_shapes={"design": "string", "solve_for": "string", "axes": "object"},
    )
    add(
        REPEATED_MEASURES_ANOVA_OPERATION_IDS, ("response", "subject", "within"),
        optional_bindings=("between",),
        binding_shapes={
            "response": "column",
            "subject": "column",
            "within": "column_or_columns",
            "between": "column",
        },
        option_shapes={"correction": "string"},
    )
    add(
        "resampling.bootstrap", ("values",),
        required_options=("statistic_id", "n_resamples", "seed", "confidence_level", "interval_method"),
        option_shapes={
            "statistic_id": "string",
            "n_resamples": "integer",
            "seed": "integer",
            "confidence_level": "number",
            "interval_method": "string",
        },
        option_levels={"confidence_level": CONFIDENCE},
    )
    add(
        "resampling.permutation", ("left", "right"),
        required_options=("statistic_id", "n_resamples", "seed", "alternative"),
        option_shapes={
            "statistic_id": "string",
            "n_resamples": "integer",
            "seed": "integer",
            "alternative": "string",
        },
    )
    add(
        "roc.curve", ("truth", "scores"),
        nullable_options=("quantile_grid_size", "constraint_policy", "cost_policy"),
        required_options=("positive_label",),
        option_shapes={
            "positive_label": "any",
            "score_semantics": "string",
            "threshold_policy": "string",
            "quantile_grid_size": "integer",
            "max_thresholds": "integer",
            "missing_policy": "string",
            "constraint_policy": "object",
            "cost_policy": "object",
        },
    )
    add(
        "roc.calibration", ("truth", "scores"),
        required_options=("positive_label", "score_semantics", "calibration_method", "n_bins"),
        option_shapes={
            "positive_label": "any",
            "score_semantics": "string",
            "calibration_method": "string",
            "n_bins": "integer",
            "max_bins": "integer",
            "missing_policy": "string",
        },
    )
    add(
        SPATIAL_STATISTICS_OPERATION_IDS, ("values", "weights"),
        binding_shapes={"values": "column", "weights": "columns"},
        required_options=("weight_policy", "permutation_policy"),
        option_shapes={"weight_policy": "object", "permutation_policy": "object"},
    )


def _survival_and_controls(add: Callable[..., None]) -> None:
    interval = {"ci_method": "string", "confidence_level": "number", "tau": "number"}
    duration = dict(bindings=("duration", "event"), optional_bindings=("entry", "group"))
    curve = dict(**duration, option_shapes=interval, option_levels={"confidence_level": CONFIDENCE})
    add("survival.kaplan_meier", nullable_options=("tau",), **curve)
    add("survival.log_rank", option_shapes={"tie_policy": "string"}, **duration)
    add("survival.rmst", required_options=("tau",), **curve)

    controls = {
        "treated_indicator_column": "string",
        "post_indicator_column": "string",
        "unit_column": "string",
        "time_column": "string",
        "treated_unit": "label",
        "donor_pool": "array",
        "periods": "array",
        "pre_periods": "array",
        "post_periods": "array",
    }
    policies = {"solver_policy": "object", "tolerance_policy": "object"}
    required = ("treated_unit", "pre_periods", "post_periods")
    derived = ("unit_column", "time_column", "periods", *policies)
    add(
        "synthetic_control.fit", ("outcomes",), binding_shapes={"outcomes": "columns"},
        required_options=required, option_shapes={**controls, **policies}, nullable_options=(*derived, "donor_pool"),
    )
    add(
        "synthetic_control.placebo", ("outcomes",), binding_shapes={"outcomes": "columns"},
        required_options=(*required, "donor_pool", "placebo_policy"), nullable_options=derived,
        option_shapes={**controls, "placebo_policy": "object", **policies},
    )


def _time_series(add: Callable[..., None]) -> None:
    single = ("time", "value")
    multiple = {"time": "column", "values": "columns"}
    ordered = {"time_order": "string"}
    levels = {"confidence_level": CONFIDENCE}
    autocorrelation = {**ordered, "nlags": "integer", "confidence_level": "number"}
    for name, extra in (("time_series.acf", {"adjusted": "boolean"}), ("time_series.pacf", {"method": "string"})):
        add(name, single, required_options=("time_order", "nlags"),
            option_shapes={**autocorrelation, **extra}, option_levels=levels,
            nullable_options=tuple(key for key, shape in extra.items() if shape == "boolean"))
    add(
        "time_series.adf", single, required_options=("time_order",),
        option_shapes={**ordered, "regression": "string", "autolag": "string", "max_lag": "integer"},
    )
    add(
        "time_series.kpss", single, required_options=("time_order",),
        option_shapes={**ordered, "regression": "string", "nlags": "any"},
    )
    forecast = {"forecast_horizon": "integer", "confidence_level": "number"}
    add(
        "time_series.arima", single, required_options=("time_order", "order"),
        option_shapes={**ordered, "order": "array", "seasonal_order": "array", "trend": "string", **forecast},
        option_levels=levels,
    )
    lags = {**ordered, "lags": "integer", "trend": "string"}
    add(
        "time_series.var", tuple(multiple), binding_shapes=multiple, required_options=("time_order", "lags"),
        option_shapes={**lags, **forecast, "stability_policy": "string"}, option_levels=levels,
    )
    add(
        "time_series.irf", tuple(multiple), binding_shapes=multiple, required_options=("time_order", "lags"),
        nullable_options=("orthogonalized",),
        option_shapes={**lags, "horizon": "integer", "orthogonalized": "boolean",
                       "confidence_level": "number", "ci_method": "string", "stability_policy": "string"},
        option_levels=levels,
    )
    differences = {"det_order": "integer", "k_ar_diff": "integer"}
    add(
        "time_series.cointegration", tuple(multiple), binding_shapes=multiple,
        required_options=("time_order", "method"),
        option_shapes={**ordered, "method": "string", "confidence_level": "number",
                       "max_lag": "integer", "trend": "string", **differences},
        option_levels=levels,
    )
    add(
        "time_series.vecm", tuple(multiple), binding_shapes=multiple, required_options=("time_order", "deterministic"),
        option_shapes={**ordered, **differences, "deterministic": "string", **forecast}, option_levels=levels,
    )
    add(
        "time_series.granger", ("time", "cause", "effect"), required_options=("time_order", "max_lag"),
        option_shapes={**ordered, "max_lag": "integer", "test": "string"},
    )
