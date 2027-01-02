"""Shared operation labels and bounded result views for Workbench clients.

The operation registry, workflow contracts and dedicated endpoints own what an
operation does and how it executes; this table owns only the words a person
sees when picking one: a title, one line on what it is for, and the group it
sits in. Groups follow the order a study usually moves in, from preparing data
to reporting. ``tests/test_operation_catalog.py`` fails when a registered
operation has no entry here, so a new capability arrives with its own words.
An operation added at runtime without an entry still appears, under "More",
with a title derived from its id and the first sentence of its summary.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, NamedTuple

GROUPS: tuple[tuple[str, str], ...] = (
    ("prepare", "Prepare data"),
    ("explore", "Describe & explore"),
    ("test", "Compare & test"),
    ("model", "Estimate models"),
    ("check", "Check a model"),
    ("time_series", "Time series"),
    ("causal", "Causal designs"),
    ("multivariate", "Multivariate & scales"),
    ("survival", "Survival"),
    ("predict", "Prediction"),
    ("quant", "Quantitative research"),
    ("spatial", "Spatial"),
    ("plan", "Power & meta-analysis"),
    ("missing", "Missing data"),
    ("share", "Report & export"),
    ("advanced", "Advanced"),
)
FALLBACK_GROUP = ("more", "More")


class Presentation(NamedTuple):
    group: str
    title: str
    blurb: str


P = Presentation

PRESENTATION: Mapping[str, Presentation] = {
    # Prepare data
    "data.import": P("prepare", "Import a dataset", "Upload a CSV, Excel, Parquet, SQLite, Stata or SPSS file as a new source."),
    "metadata.edit": P("prepare", "Edit variable metadata", "Labels, value labels, measurement levels and missing-value codes."),
    "data.column.cast": P("prepare", "Change a column's type", "Convert one column to another type in a new dataset step."),
    "data.columns.cast": P("prepare", "Change several column types", "Convert several columns at once in one new dataset step."),
    "data.rename": P("prepare", "Rename columns", "Give columns new names; collisions are refused."),
    "data.recode": P("prepare", "Recode into a new variable", "Map values and ranges to new codes by ordered rules, like SPSS RECODE INTO."),
    "data.subset": P("prepare", "Filter rows and columns", "Keep the rows that meet conditions and the columns you name."),
    "data.dedupe": P("prepare", "Remove duplicate rows", "Drop repeated rows by a key, keeping the first or last."),
    "data.fill_missing": P("prepare", "Fill missing values", "Replace missing values column by column with a stated rule."),
    "data.aggregate": P("prepare", "Aggregate by groups", "Collapse rows to one per group with named summaries."),
    "data.merge": P("prepare", "Merge datasets", "Join another dataset on key columns."),
    "data.append": P("prepare", "Append datasets", "Stack another dataset's rows under this one."),
    "data.reshape": P("prepare", "Reshape wide or long", "Turn columns into rows or rows into columns."),
    "data.tsset": P("prepare", "Set the time index", "Declare the time or panel-time index and sort by it."),
    "data.lag": P("prepare", "Create lags", "Add lagged copies of columns along the time index."),
    "data.row_index": P("prepare", "Number the rows", "Add each row's position in the current order, for data already in time order."),
    "data.feature_recipe": P("prepare", "Create a feature", "Derive a new column from a registered recipe."),
    "statistical.derive_numeric": P("prepare", "Derive a numeric column", "Natural log of a column, or the product of two."),
    "statistical.derive_boolean": P("prepare", "Derive group indicators", "Flag rows above or below percentile thresholds."),
    # Describe & explore
    "statistical.explore": P("explore", "Explore the data", "Summaries, missing-value tables, frequency tables, correlations or scatter plots."),
    "statistical.derived_group_summarize": P("explore", "Summarize by derived group", "Describe columns within each derived group."),
    "nonparametric.robust_summary": P("explore", "Robust summary", "Median, trimmed and winsorized means for skewed data."),
    "missingness.profile": P("explore", "Missing-data profile", "Where values are missing and how patterns co-occur."),
    "network.centrality": P("explore", "Network centrality", "Degree, closeness, betweenness and eigenvector centrality of each node."),
    # Compare & test
    "test.t_tests": P("test", "t-test (two groups)", "Welch two-sample t-test of a numeric outcome across two groups."),
    "test.anova": P("test", "One-way ANOVA", "Compare a numeric outcome across three or more groups."),
    "test.chi_square": P("test", "Chi-square test", "Independence of two categorical variables."),
    "test.fisher_exact": P("test", "Fisher's exact test", "Independence in tables too sparse for chi-square."),
    "test.proportions": P("test", "Two-proportion comparison", "Rate difference, risk ratio and odds ratio with intervals."),
    "test.causal_direction": P("test", "Causal direction of a pair", "Continuous variables only. Discrete inputs return a refusal and non-causal alternatives."),
    "test.discrete_causal_graph": P("test", "Discrete causal graph", "PC algorithm over categorical and binary columns: a pair's direct edge and causal path."),
    "test.correlations": P("test", "Pearson correlations", "Correlation for every pair of numeric columns."),
    "test.rank_correlations": P("test", "Rank correlations", "Spearman and Kendall, for monotonic association."),
    "test.nonparametric": P("test", "Rank tests for groups", "Mann–Whitney U and Kruskal–Wallis, without assuming normality."),
    "test.evidence": P("test", "Effect sizes and follow-ups", "Effect sizes, post-hoc comparisons, variance tests, paired and one-sample tests."),
    "nonparametric.mann_whitney": P("test", "Mann–Whitney U", "Rank test of a difference between two independent groups."),
    "nonparametric.wilcoxon_signed_rank": P("test", "Wilcoxon signed-rank", "Rank test for paired measurements."),
    "nonparametric.kruskal_wallis": P("test", "Kruskal–Wallis", "Rank test across three or more independent groups."),
    "nonparametric.friedman": P("test", "Friedman test", "Rank test across repeated measurements of the same subjects."),
    "nonparametric.spearman": P("test", "Spearman correlation", "Rank correlation between two variables."),
    "nonparametric.kendall": P("test", "Kendall's tau", "Rank correlation robust to ties and small samples."),
    "categorical.cramers_v": P("test", "Cramér's V", "Strength of association between two categorical variables."),
    "categorical.mcnemar": P("test", "McNemar's test", "Change in a paired yes/no outcome."),
    "multiple_comparisons.games_howell": P("test", "Games–Howell comparisons", "Pairwise group comparisons without equal variances."),
    "multiple_comparisons.scheffe": P("test", "Scheffé comparisons", "Conservative pairwise comparisons after ANOVA."),
    "repeated_measures_anova.repeated_only": P("test", "Repeated-measures ANOVA", "Within-subject factors measured on the same subjects."),
    "repeated_measures_anova.mixed_design": P("test", "Mixed-design ANOVA", "Within-subject and between-subject factors together."),
    "resampling.bootstrap": P("test", "Bootstrap", "Confidence intervals by resampling the data."),
    "resampling.permutation": P("test", "Permutation test", "A p-value from the statistic's permutation distribution."),
    # Estimate models
    "model.draft": P("model", "New model", "Choose an outcome, predictors and estimator for a new analysis."),
    "model.genesis": P("model", "Estimate models", "Fit one or more models from the source table."),
    "model.auto": P("model", "Suggest a model", "Pick an estimator from the outcome's type."),
    "model.rerun": P("model", "Rerun with changes", "Change this model's settings and estimate it again."),
    "glm.beta": P("model", "Beta regression", "Outcomes that are proportions strictly between 0 and 1."),
    "glm.zero_inflated_poisson": P("model", "Zero-inflated Poisson", "Counts with more zeros than a Poisson allows."),
    "glm.zero_inflated_negative_binomial": P("model", "Zero-inflated negative binomial", "Overdispersed counts with excess zeros."),
    "glm.hurdle_poisson": P("model", "Hurdle Poisson", "Whether a count is zero, then how large it is."),
    "glm.hurdle_negative_binomial": P("model", "Hurdle negative binomial", "Hurdle model for overdispersed counts."),
    "iv.gmm": P("model", "IV by GMM", "Instrumental-variables estimation by generalized method of moments."),
    "model.time_series.arma_garch": P("model", "ARMA–GARCH", "Mean and volatility of a time series together."),
    "model.time_series.ets": P("model", "Exponential smoothing (ETS)", "Error, trend and seasonal smoothing for forecasting."),
    # Check a model
    "postestimation.wald": P("check", "Wald test", "Jointly test restrictions on a model's coefficients."),
    "postestimation.lincom": P("check", "Linear combination", "Estimate a sum or difference of coefficients with its standard error."),
    "postestimation.nlcom": P("check", "Nonlinear combination", "A smooth function of coefficients, by the delta method."),
    "postestimation.discrete_change": P("check", "Finite probability change",
        "Average the change in predicted probability after shifting a Logit predictor."),
    "postestimation.margins": P("check", "Marginal effects", "How the predicted outcome changes with each regressor."),
    "postestimation.lr": P("check", "Likelihood-ratio test", "Compare a restricted model with the fuller one it is nested in."),
    "model.joint_f_test": P("check", "Joint F-test", "Whether groups of OLS terms are jointly zero."),
    "model.white_test": P("check", "White test", "Heteroskedasticity in a completed OLS model."),
    "model.quadratic_stationary_point": P("check", "Turning point", "Where a linear-plus-squared effect peaks or bottoms out."),
    "model.compare": P("check", "Compare models", "Set two models side by side."),
    "diagnostics.breusch_pagan": P("check", "Breusch–Pagan test", "Heteroskedasticity linked to the regressors."),
    "diagnostics.white": P("check", "White test (standalone)", "General heteroskedasticity from a design you declare."),
    "diagnostics.breusch_godfrey": P("check", "Breusch–Godfrey test", "Serial correlation in regression residuals."),
    "diagnostics.reset": P("check", "RESET test", "Omitted nonlinearity in the functional form."),
    "diagnostics.vif": P("check", "Variance inflation (VIF)", "Collinearity among regressors."),
    "diagnostics.influence": P("check", "Influential observations", "Leverage, Cook's distance and other influence measures."),
    "iv.weak_instruments": P("check", "First-stage relevance", "Partial F, partial R² and robust Wald per endogenous regressor; no strength cut-off."),
    "iv.first_stage": P("check", "IV first-stage coefficients", "View first-stage coefficients, robust standard errors, and the joint instrument test."),
    "iv.ar_confidence": P("check", "Anderson–Rubin confidence set", "Compute the 95% AR set for a fixed IV model; validity remains an assumption."),
    "roc.curve": P("check", "ROC curve", "Discrimination of a predicted score: ROC and AUC."),
    "roc.calibration": P("check", "Calibration", "Whether predicted probabilities match observed rates."),
    # Time series
    "time_series.acf": P("time_series", "Autocorrelation (ACF)", "Correlation of a series with its own lags."),
    "time_series.pacf": P("time_series", "Partial autocorrelation (PACF)", "Lag correlations net of shorter lags."),
    "time_series.adf": P("time_series", "ADF unit-root test", "Augmented Dickey–Fuller test for a unit root."),
    "time_series.kpss": P("time_series", "KPSS stationarity test", "Tests stationarity as the null, the reverse of ADF."),
    "time_series.arima": P("time_series", "ARIMA", "Autoregressive integrated moving-average model."),
    "time_series.var": P("time_series", "Vector autoregression (VAR)", "Several series explained by each other's lags."),
    "time_series.vecm": P("time_series", "Error-correction model (VECM)", "VAR for cointegrated series."),
    "time_series.cointegration": P("time_series", "Cointegration test", "Whether non-stationary series share a long-run relation."),
    "time_series.granger": P("time_series", "Granger causality", "Whether one series' past helps predict another."),
    "time_series.irf": P("time_series", "Impulse responses", "How a shock to one series moves the others over time."),
    "time_series.local_level": P("time_series", "Local-level forecast · Rust", "Filter and forecast a changing level using supplied noise variances and prior."),
    "time_series.local_level_fit": P("time_series", "Local-level fit · Rust", "Fit the noise scale from training data with a declared variance ratio."),
    "time_series.correlogram": P("time_series", "ACF and PACF · Rust", "Inspect lag correlations together on an ordered regular series."),
    "time_series.stationarity_statistic": P("time_series", "ADF or KPSS statistic · Rust", "Compute a fixed-lag diagnostic on a complete, regular series."),
    "time_series.native_arima": P("time_series", "ARIMA forecast · Rust", "Fit AR, MA, ARMA or ARIMA with residual diagnostics and an optional holdout."),
    "time_series.arima_residual_check": P("time_series", "ARIMA residual check · Rust", "Forecast with ARIMA and assess residual lag dependence using Ljung–Box."),
    "time_series.native_sarima": P("time_series", "Seasonal ARIMA forecast · Rust", "Model regular seasonal dynamics and compare held-out forecasts with a seasonal baseline."),
    "time_series.native_arimax": P("time_series", "ARIMAX scenario forecast · Rust", "Forecast a regular series under supplied future predictor values."),
    "time_series.native_sarimax": P("time_series", "SARIMAX scenario forecast · Rust", "Forecast seasonal dynamics under supplied future predictor values."),
    "time_series.native_var": P("time_series", "Vector autoregression · Rust", "Forecast several series, test lag restrictions or inspect innovation responses."),
    "time_series.native_vecm": P("time_series", "Rank-one VECM · Rust", "Forecast two level series at a declared cointegration rank of one."),
    "time_series.johansen_rank": P("time_series", "Johansen rank diagnostics · Rust", "Compare trace and maximum-eigenvalue statistics for three or four series."),
    "time_series.varma11_fixed_ma": P("time_series", "VARMA(1,1) with fixed MA · Rust", "Forecast two series with a supplied diagonal MA coefficient."),
    "time_series.native_arfima": P("time_series", "ARFIMA(0,d,0) forecast · Rust", "Estimate or supply fractional differencing and inspect exact conditional forecasts."),
    "time_series.markov_switching": P("time_series", "Markov switching mean · Rust", "Estimate two mean regimes and forecast the resulting mixture."),
    "time_series.holt_winters_additive": P("time_series", "Additive Holt-Winters · Rust", "Forecast level, trend, and additive seasonality with supplied smoothing."),
    "time_series.holt_winters_fit_alpha": P("time_series", "Holt-Winters with holdout · Rust", "Select level smoothing using training errors and evaluate on a reserved suffix."),
    "time_series.holt_winters_fit_joint": P("time_series", "Holt-Winters joint fit · Rust", "Estimate level, trend and seasonal smoothing together; optionally test on a holdout."),
    "time_series.ets_trend": P("time_series", "Additive ETS trend · Rust", "Fit initial level and slope at supplied smoothing and optional damping."),
    "time_series.ets_trend_estimate": P("time_series", "Estimated ETS trend · Rust", "Fit one or both smoothing coefficients and assess an optional holdout."),
    "time_series.native_volatility": P("time_series", "ARCH and GARCH volatility · Rust", "Fit conditional variance, with asymmetric GJR-GARCH available."),
    "time_series.native_egarch": P("time_series", "EGARCH one-step variance · Rust", "Fit asymmetric log variance and forecast one period of conditional variance."),
    "time_series.native_igarch": P("time_series", "IGARCH(1,1) volatility · Rust", "Fit integrated conditional variance and compare rolling held-out forecasts."),
    "time_series.figarch_fixed": P("time_series", "Fixed-coefficient FIGARCH · Rust", "Filter long-memory variance at supplied coefficients and declared lag truncation."),
    # Causal designs
    "treatment_effects.estimate": P("causal", "Treatment effect", "ATE, ATT or ATC adjusted for covariates; not an OLS coefficient when effects vary."),
    "matching.att": P("causal", "Propensity-score matching", "Average effect on the treated by nearest-neighbour matching."),
    "matching.balance": P("causal", "Covariate balance", "How well treated and control groups match on covariates."),
    "synthetic_control.fit": P("causal", "Synthetic control", "Build a weighted control unit for one treated unit."),
    "synthetic_control.placebo": P("causal", "Synthetic-control placebos", "Rerun the fit on donor units to judge significance."),
    # Multivariate & scales
    "multivariate.pca": P("multivariate", "Principal components", "Summarize many correlated variables with a few components."),
    "multivariate.efa": P("multivariate", "Exploratory factor analysis", "Latent factors behind a set of items."),
    "multivariate.cronbach_alpha": P("multivariate", "Cronbach's alpha", "Internal consistency of a scale."),
    "multivariate.clustering": P("multivariate", "Cluster analysis", "Group observations by similarity."),
    "multivariate.discriminant": P("multivariate", "Discriminant analysis", "Which variables separate known groups."),
    "multivariate.manova": P("multivariate", "MANOVA", "Group differences on several outcomes at once."),
    "multivariate.correspondence": P("multivariate", "Correspondence analysis", "Map the association in a two-way table."),
    "multivariate.mca": P("multivariate", "Multiple correspondence", "Correspondence analysis for several categorical variables."),
    # Survival
    "survival.kaplan_meier": P("survival", "Kaplan–Meier curves", "Survival probability over time, by group."),
    "survival.log_rank": P("survival", "Log-rank test", "Whether survival curves differ between groups."),
    "survival.rmst": P("survival", "Restricted mean survival", "Average event-free time up to a chosen horizon."),
    # Prediction
    "prediction.prediction_lasso": P("predict", "Lasso prediction", "L1-penalized linear prediction, checked out of sample."),
    "prediction.prediction_ridge": P("predict", "Ridge prediction", "L2-penalized linear prediction, checked out of sample."),
    "prediction.native_ridge": P("predict", "Ridge with holdout · C++", "Fit on the training prefix and compare test errors with a training-mean baseline."),
    "prediction.native_forest_apply": P("predict", "Predict with saved forest · C++", "Apply a saved forest to new data; a classifier adds probabilities and labels."),
    "prediction.native_ridge_selection": P("predict", "Ridge penalty selection · C++", "Choose a penalty on validation rows and score it on an untouched final holdout."),
    "prediction.native_elastic_net": P("predict", "Elastic Net with holdout · C++", "Combine L1 and L2 penalties and check predictions against a holdout."),
    "prediction.native_logistic": P("predict", "Logistic classification · C++", "Fit binary probabilities and compare holdout scores with training prevalence."),
    "prediction.native_cart": P("predict", "Classification tree · C++", "Compare held-out probabilities with training prevalence and inspect the learned splits."),
    "prediction.native_cart_regression": P("predict", "Regression tree · C++", "Inspect squared-error splits and compare held-out predictions with the training mean."),
    "prediction.native_random_forest_regression": P("predict", "Random forest regression · C++", "Compare seeded tree-ensemble predictions with the training mean."),
    "prediction.native_random_forest_classification": P("predict", "Random forest classifier · C++", "Compare seeded binary probabilities with the training prevalence."),
    "quant.replay": P("quant", "Portfolio replay · Rust", "Replay portfolio weights with trading costs and explicit signal times."),
    "quant.replay_fee_comparison": P("quant", "Portfolio fee comparison · Rust", "Replay the same target weights at two trading fee levels and compare net paths."),
    "quant.replay_tail_risk": P("quant", "Portfolio tail risk · Rust", "Compute VaR and expected shortfall from simulated net returns through a completed period."),
    "quant.rolling_risk": P("quant", "Rolling asset risk · Rust", "Measure rolling volatility and latest-window covariance for aligned returns."),
    "quant.min_variance": P("quant", "Long-only min variance · Rust", "Estimate weights from a completed return window with explicit covariance shrinkage."),
    "quant.min_variance_walk_forward": P("quant", "Walk-forward portfolio · Rust", "Compare rolling minimum variance with an equal-weight benchmark after fees."),
    "prediction.prediction_random_forest": P("predict", "Random-forest prediction", "Tree-ensemble prediction, checked out of sample."),
    "resample.oversample": P("predict", "Oversample training data", "Repeat minority-class rows in the training split."),
    "resample.undersample": P("predict", "Undersample training data", "Drop majority-class rows in the training split."),
    "resample.smote": P("predict", "SMOTE", "Synthesize minority-class rows in the training split."),
    # Spatial
    "spatial.moran_i": P("spatial", "Moran's I", "Global spatial autocorrelation."),
    "spatial.geary_c": P("spatial", "Geary's C", "Spatial autocorrelation weighted toward local differences."),
    "spatial.getis_ord_g": P("spatial", "Getis–Ord G", "Clustering of high or low values."),
    # Power & meta-analysis
    "power_analysis.solve": P("plan", "Power analysis", "Solve for sample size, power, effect size or alpha."),
    "power_analysis.sensitivity_grid": P("plan", "Power sensitivity grid", "Power across a grid of sample and effect sizes."),
    "meta.effect_size": P("plan", "Study effect sizes", "Compute each study's effect size and its variance."),
    "meta.combine": P("plan", "Meta-analysis", "Pool study effects: fixed effect, DerSimonian–Laird or Paule–Mandel."),
    # Missing data
    "imputation.mice": P("missing", "Multiple imputation (MICE)", "Impute missing values by chained equations."),
    "missing_data.rubin_pool": P("missing", "Pool imputed results", "Combine estimates across imputations by Rubin's rules."),
    # Report & export
    "export.dataset": P("share", "Export a selected dataset", "Review the export options and confirm to save the selected dataset."),
    "export.analysis_script": P("share", "Export an analysis script", "Review the selected analysis and confirm to save its reproduction script as a ZIP."),
    "report.compose": P("share", "Compose a report", "Assemble completed steps into a report."),
    "table.export": P("share", "Export tables", "Selected result tables as an Excel workbook."),
    "data.export": P("share", "Export data", "Save the current dataset as a file."),
    "script.export": P("share", "Export a script", "Reproduce this analysis as a Stata, R or Python script."),
    # Advanced
    "graph.fork": P("advanced", "Branch from here", "Start a new branch from the selected step."),
    "external.query": P("advanced", "Query an external tool", "Send reviewed arguments to an admitted HTTPS tool with your approval."),
    "operation.multi_step": P("advanced", "Multi-step workflow", "Run several steps under one confirmation."),
    "code.execute": P("advanced", "Run Python code", "Transform the dataset with sandboxed Python."),
    "model.custom": P("advanced", "Custom model", "Run an admitted custom model from a notebook."),
}


_GROUP_INDEX = {key: index for index, (key, _label) in enumerate(GROUPS)}
_GROUP_LABEL = dict(GROUPS)


def _first_sentence(text: str) -> str:
    line = " ".join(text.split())
    head, dot, _rest = line.partition(". ")
    return head + "." if dot else line


def operation_title(operation_id: str) -> str | None:
    entry = PRESENTATION.get(operation_id)
    return entry.title if entry else None


def describe_impact(counts):
    """Describe only aggregate counts. Include neither row examples nor group labels."""
    def number(field, label):
        count = counts[field]
        return f"{count} {label}" + ("" if count == 1 else "s")

    if "duplicate_keys" in counts:
        return (f"{number('duplicate_keys', 'duplicate key')} across {number('rows_in_duplicates', 'row')}. "
                f"{number('rows_removed', 'row')} removed.")
    if "new_missing" in counts:
        return (f"{number('missing_before', 'missing value')} before recoding. "
                f"{counts['new_missing']} newly missing, {counts['missing_after']} missing after recoding.")
    groups = f" across {number('groups', 'group')}" if "groups" in counts else ""
    return (f"{number('missing_cells_before', 'missing cell')}{groups} before cleaning. "
            f"{counts['missing_cells_after']} still missing, {number('rows_removed', 'row')} removed.")


def named_alternatives(operations):
    return f" Alternatives: {', '.join(operations)}." if operations else ""


def reviewed_effects(checks):
    return [f"{item['workflow_step_id']} · {item['message']}" for item in checks
            if item.get("impact") or item.get("code") == "METHOD_NOT_APPLICABLE"]


def foreseen_refusals(checks):
    """The steps a preview already knows will give no estimate, as the outcome each would record."""
    return {item["workflow_step_id"]: {
        "state": "not_applicable", "alternatives": list(item["alternatives"]),
        "reason": item["message"].removesuffix(named_alternatives(item["alternatives"])),
    } for item in checks if item.get("code") == "METHOD_NOT_APPLICABLE"}


def reviewed_refusal(reason, steps):
    """A refusal under its step's public name, when one step owns it; only the machine identifiers go."""
    from ..engine.capabilities import model_label

    for number, step in enumerate(steps, 1):
        identity, operation_id = f"workflow step {step.get('step_id')} ", str(step.get("operation_id"))
        spec = step.get("spec")
        family = spec.get("model_family") if isinstance(spec, Mapping) else None
        located = reason.startswith(identity)
        words = reason.removeprefix(identity).removeprefix(f"({operation_id}) ").removeprefix("blocked: ")
        if not located and not words.startswith(f"{operation_id} "):
            continue
        words = words.removeprefix(f"{operation_id} ")
        named = isinstance(family, str) and words.startswith(f"{family} ")
        name = model_label(family) if named else present(operation_id, "")["name"]
        position = f"Step {number} · " if located and len(steps) > 1 else ""
        return {"reader_message": f"{position}{name}: {words.removeprefix(f'{family} ') if named else words}"}
    return {}


def review_step(operation_id, spec, summary):
    """Name the bound choice and describe the effect in the reviewer's vocabulary."""
    info = present(operation_id, summary)
    if operation_id.startswith("data."):
        from ..data_operation_registry import get_data_operation

        declaration = get_data_operation(operation_id)
        if declaration and declaration.impact:
            return info["name"], declaration.sentence(spec)
    family = spec.get("model_family")
    if family and spec.get("branches"):
        from ..engine.capabilities import model_label

        label = model_label(family)
        outcomes = list(dict.fromkeys(str(b["outcome"]) for b in spec["branches"] if b.get("outcome")))
        if outcomes:
            return str(label), f"Fit {label} for {', '.join(outcomes)}."
        return str(label), f"Fit {label}."
    if operation_id == "postestimation.margins":
        location = "at the predictor means" if spec.get("at") == "means" else "averaged over the estimation sample"
        variables = ", ".join(spec.get("variables") or [])
        terms = f" for {variables}" if variables else ""
        return info["name"], f"Estimate marginal effects{terms}, {location}."
    return info["name"], info["blurb"]


def present(operation_id: str, summary: str) -> dict[str, object]:
    """The catalog fields a person reads: title, one line, and group."""
    entry = PRESENTATION.get(operation_id)
    if entry is None:
        group, label = FALLBACK_GROUP
        return {
            "name": operation_id.replace(".", " ").replace("_", " ").capitalize(),
            "blurb": _first_sentence(summary),
            "group": group,
            "group_label": label,
            "group_order": len(GROUPS),
        }
    return {
        "name": entry.title,
        "blurb": entry.blurb,
        "group": entry.group,
        "group_label": _GROUP_LABEL[entry.group],
        "group_order": _GROUP_INDEX[entry.group],
    }


def bounded_audit_content(payload: Mapping[str, Any]) -> str:
    """Bound model-visible prose while retaining the complete structured audit."""
    content = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    if len(content) <= 24_000:
        return content
    summary = {key:payload[key] for key in (
        "proposal_id", "revision", "operation_id", "fingerprint", "status"
    ) if key in payload}
    summary["details_omitted"] = (
        "Details exceed the conversation budget; full content remains in the review card and audit record."
    )
    return json.dumps(summary, ensure_ascii=False, sort_keys=True)


def json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True))


STRING_MARKER = "… [truncated]"


def _truncation_note(original: Any, projected: Any) -> str:
    if isinstance(original, list) and isinstance(projected, list):
        return f"kept {len(projected)} of {len(original)}"
    return "shortened"


def _is_empty_projection(value: Any) -> bool:
    if isinstance(value, (Mapping, list)):
        return not value
    return isinstance(value, str) and value in {"", STRING_MARKER}


def fit_entries(
    entries: list[tuple[str, Any]],
    budget: int,
    *,
    omitted_key: str,
    truncated_key: str,
    fixed: Mapping[str, Any] | None = None,
    already_omitted: list[str] | None = None,
) -> dict[str, Any]:
    """Fit named sections into ``budget``, naming every section that was cut.

    Sections small enough for an equal share are kept whole first, so a large
    early section cannot crowd out a status flag after it. The remaining room
    then goes to the large sections in order, each taking what is left: the
    caller's order is its priority. A section that does not fit whole is
    shortened or omitted, and the result says which, so the reader never takes
    a cut section for an absent one.
    """

    order = [key for key, _ in entries]
    share = budget // max(len(entries), 1)
    kept: dict[str, Any] = {}
    large = []
    for key, item in entries:
        size, key_size = json_size(item), json_size(key)
        if size + key_size + 4 <= share:
            kept[key] = item
        else:
            large.append((key, item, size, key_size))
    omitted = [entry[0] for entry in large]
    truncated: dict[str, str] = {}

    def assemble() -> dict[str, Any]:
        out: dict[str, Any] = dict(fixed or {})
        out.update((key, kept[key]) for key in order if key in kept)
        names = [*(already_omitted or []), *omitted]
        if names or omitted_key in (fixed or {}):
            out[omitted_key] = names
        if truncated:
            out[truncated_key] = dict(truncated)
        return out

    for key, item, size, key_size in large:
        omitted.remove(key)
        whole_room = budget - json_size(assemble()) - key_size - 2
        if size <= whole_room:
            kept[key] = item
            continue
        note_room = len(json.dumps({key: "kept 99999 of 99999"}, ensure_ascii=False)) + len(truncated_key) + 6
        room = whole_room - note_room
        projected = project_oversized(item, room) if room > 16 else None
        if projected is None or _is_empty_projection(projected):
            omitted.append(key)
            continue
        kept[key] = projected
        truncated[key] = _truncation_note(item, projected)

    result = assemble()
    for key in reversed(order):
        if json_size(result) <= budget:
            break
        if key in kept:
            del kept[key]
            truncated.pop(key, None)
            omitted.append(key)
            result = assemble()
    return result


def project_value(value: Any, budget: int) -> Any:
    """Recursively keep a useful prefix of an oversized JSON value.

    A mapping that loses keys or shortens values names them under
    ``_omitted_keys`` and ``_truncated_keys``; a shortened list keeps a prefix
    and its parent says how many items were kept.
    """

    return value if json_size(value) <= budget else project_oversized(value, budget)


def project_oversized(value: Any, budget: int) -> Any:
    if isinstance(value, Mapping):
        return fit_entries(
            [(str(key), item) for key, item in value.items()],
            budget,
            omitted_key="_omitted_keys",
            truncated_key="_truncated_keys",
        )
    if isinstance(value, list):
        projected: list[Any] = []
        size = 2
        for item in value:
            room = budget - size - 2
            if room <= 2:
                break
            candidate = project_value(item, room)
            if projected and candidate is not item:
                break
            size += json_size(candidate) + (2 if projected else 0)
            if size > budget:
                break
            projected.append(candidate)
        return projected
    if isinstance(value, str):
        return str(value)[: max(0, budget - len(json.dumps(STRING_MARKER, ensure_ascii=False))) - 2] + STRING_MARKER
    return value


RESULT_VIEW_CHARS = 12_000
LONG_LIST = 12
_LIST_HEAD, _LIST_TAIL = 6, 2


def _shorten_lists(value: Any) -> Any:
    """Every key and scalar kept; only long lists shortened, saying how long they were."""

    if isinstance(value, Mapping):
        return {key: _shorten_lists(item) for key, item in value.items()}
    if isinstance(value, list):
        if len(value) > LONG_LIST:
            return {"_shortened_list": {"length": len(value), "first": _shorten_lists(value[:_LIST_HEAD]),
                                        "last": _shorten_lists(value[-_LIST_TAIL:])}}
        return [_shorten_lists(item) for item in value]
    return value


def result_view(payload: Mapping[str, Any], *, budget: int = RESULT_VIEW_CHARS) -> str:
    """Keep estimates and short tables intact. Mark omitted results and link their stored evidence."""

    view = _shorten_lists(payload)
    text = json.dumps(view, ensure_ascii=False, sort_keys=True)
    if len(text) <= budget and view == payload:
        return text
    note = ("Workbench: this result was shortened for the conversation (long lists show their first and last "
            "items and their length). The full result is on record: read an artifact with "
            "inspect_operation_artifact and its artifact_id.\n")
    if len(text) > budget - len(note):
        text = json.dumps(project_value(view, budget - len(note)), ensure_ascii=False, sort_keys=True)
    return note + text


RESULT_READS = frozenset({
    "inspect_result_summary", "inspect_diagnostics", "inspect_statistical_evidence", "inspect_time_series_summary",
    "inspect_project_model_coefficients", "inspect_project_statistical_evidence", "inspect_operation_artifact",
    "inspect_notebook_workflow_results", "inspect_project_notebook_workflow_results", "inspect_artifact_preview",
    "inspect_project_model_figure_evidence", "inspect_project_linear_interaction_effects",
    "inspect_project_coefficient_transforms", "read_reports", "inspect_completed_operations", "check_model_claims",
})


def workflow_receipt_owner(receipt):
    """Return the enclosing id, None for legacy absence, or an invalid empty id on disagreement."""
    from ..repository.operation_records import result_conflict

    operation = receipt.get("operation")
    nested = operation if isinstance(operation, Mapping) else {}
    if result_conflict(receipt) or result_conflict(nested):
        return ""
    if "operation_record_id" not in receipt and "record_id" not in nested:
        return None
    record = receipt.get("operation_record_id", nested.get("record_id"))
    return record if isinstance(record, str) and nested.get("record_id", record) == record else ""


def workflow_record_id(step, owner=None):
    """Require every declared step, read and enclosing operation id to agree."""
    scope = step.get("read_with", {})
    if not isinstance(scope, Mapping):
        return None
    record = step.get("operation_record_id", scope.get("operation_record_id"))
    if (isinstance(record, str) and record and scope.get("operation_record_id", record) == record
            and (owner is None or owner == record)):
        return record
    return None


def checked_workflow_step(step, owner=None):
    """Keep legacy receipts without ids, withhold any contradictory result before publication."""
    if not isinstance(step, Mapping):
        return step
    from ..repository.operation_records import result_conflict

    if result_conflict(step) and any(step.get(k) for k in ("artifacts", "model_estimates", "research", "model_branches")):
        return {"step_id": step.get("step_id"), "status": "unverified",
                "reason": "Inspect the incomplete step before using results."}
    scope = step.get("read_with", {})
    record = workflow_record_id(step, owner)
    if owner == "" or record is None and ("operation_record_id" in step or not isinstance(scope, Mapping)
                                          or "operation_record_id" in scope):
        return {"step_id": step.get("step_id"), "status": "unverified",
                "reason": "Conflicting operation identities. Inspect the completed operation again."}
    from .model_evidence import conflicting_model_sources

    if conflicting_model_sources(step.get("model_estimates"), step.get("model_branches")):
        view = {k: step[k] for k in ("step_id", "operation_id", "artifacts_without_result_view") if k in step}
        return {**view, "status": "unverified", "reason": "Model source references disagree. Read the named models again."}
    record = record or owner
    artifacts = step.get("artifacts")
    if isinstance(artifacts, list):
        for item in artifacts:
            if not isinstance(item, Mapping):
                continue
            ref = item.get("evidence_ref")
            unavailable = item.get("available", True) is not True and item.get("result") is not None
            if unavailable or isinstance(ref, Mapping) and (
                    record and ref.get("operation_record_id", record) != record
                    or any(k in item and ref.get(k, item[k]) != item[k] for k in ("artifact_id", "artifact_type"))):
                view = {k: step[k] for k in ("step_id", "operation_id", "artifacts_without_result_view") if k in step}
                return {**view, "status": "unverified", "reason": "Inspect the registered artifact again."}
    return step


def result_runs(receipt, owner=None):
    """Resolve public receipt coordinates only, never infer ownership from the currently selected node."""
    from ..repository.operation_records import workflow_step_states
    from .model_evidence import model_runs

    def mappings(items):
        return (item for item in (items if isinstance(items, (list, tuple)) else ()) if isinstance(item, Mapping))

    if not isinstance(receipt, Mapping):
        return []
    declared = receipt.get("run_ids")
    runs = list(declared) if isinstance(declared, (list, tuple)) else []
    for step in mappings(receipt.get("results")):
        scope = step.get("read_with")
        base = (scope.get("owner_run_id") if isinstance(scope, Mapping) else None) or owner
        runs.extend(b.get("run_id") for b in mappings(step.get("model_branches")))
        runs.extend(model_runs(step.get("model_estimates")))
        for item in mappings(step.get("artifacts")):
            ref = item.get("evidence_ref")
            if "result" in item:
                runs.append((ref.get("source_run_id") if isinstance(ref, Mapping) else None) or base)
        if not step.get("model_branches") and not step.get("artifacts") and not step.get("model_estimates"):
            runs.append(base)
    if isinstance(receipt.get("workflow_state"), Mapping):
        for state in workflow_step_states(receipt).values():
            if isinstance(state, Mapping):
                runs.extend(b.get("run_id") for b in mappings(state.get("model_branches")))
    for table in (receipt, receipt.get("model_estimates")):
        runs.extend(model_runs(table))
    known = list(dict.fromkeys(r for r in runs if isinstance(r, str) and r))
    fallback = (receipt.get("produced_run_id") or receipt.get("child_run_id") or receipt.get("run_id")
                or receipt.get("owner_run_id") or owner or receipt.get("conversation_head_run_id")
                or receipt.get("active_head_run_id"))
    return known or ([fallback] if isinstance(fallback, str) and fallback else [])


def project_verified_research(content, payload):
    """Keep one readable result and its original artifact address in a guarded tool reply."""
    if not isinstance(payload, dict) or payload.get("ok") is not True or not isinstance(content, str):
        return content
    output = payload.get("output")
    if not isinstance(output, dict) or output.get("executed") is not True or not output.get("results"):
        return content
    try:
        step, = output["results"]
        if step["status"] != "completed" or not step.get("research"):
            return content
        artifact, = step["artifacts"]
        ref = artifact["evidence_ref"]
        value = artifact["result"]
        receipt = step["research"]
        address = step["read_with"]
        expected = [address["owner_run_id"] + ":" + artifact["artifact_id"]]
        if (output["operation"]["status"] != "completed" or ref["artifact_id"] != artifact["artifact_id"]
                or ref["operation_record_id"] != output["operation"]["record_id"]
                or ref["operation_record_id"] != address["operation_record_id"]
                or not re.fullmatch("[a-f0-9]{64}", ref["sha256"])
                or value["operation_id"] != step["operation_id"] or value.get("_omitted_item_count")
                or not isinstance(value["results"], list) or len(value["results"]) != 1
                or set(value["source_columns"]) != set(receipt["columns"])
                or not receipt["results"] or any(r["refs"] != expected for r in receipt["results"])):
            return content
        original = json.loads(content)
        if original != payload:
            return content
        result = original["output"]["results"][0]["artifacts"][0]["result"]
        del result["results"]
        result["results_omitted"] = 1
        result["read_with"] = "See research.results or inspect_operation_artifact with artifact_id."
        return json.dumps(original, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (KeyError, TypeError, ValueError, AttributeError):
        return content
