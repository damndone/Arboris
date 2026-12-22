"""Assumptions to justify and checks to plan for each candidate estimand."""

STAGGERED_DID_COMPARISON = (
    "For staggered absorbing adoption, use cs_did/sa_did with cohort_col. A requested TWFE benchmark uses "
    "model.genesis model_family=did, did_mode=cohort with did_cohort_col directly "
    "(first exposure per unit, 0 for never treated). Already-treated comparisons can mix heterogeneous effects. "
    "Inspect available pre-trend and Goodman-Bacon diagnostics."
)

PANEL_DID_DISCOVERY = (
    "Confirm treatment timing and eligible controls. " + STAGGERED_DID_COMPARISON
    + " Other TWFE inputs: did_mode=two_by_two with did_treat_col + did_post_col for common adoption, "
    "or did_mode=status with did_status_col for an absorbing 0/1 path."
)


_GUIDANCE = {
    "ols": (
        ("The conditional mean is linear in the chosen terms.", "A causal slope requires an identification argument."),
        ("Inspect missingness, functional form, influence and residual variance.",),
    ),
    "logit": (
        ("The binary outcome uses the declared event coding.", "The log odds are additive in the chosen terms."),
        ("Check outcome coding, separation, overlap and calibration.",),
    ),
    "probit": (
        ("The binary outcome uses the declared event coding.", "The inverse-normal mean link is appropriate."),
        ("Check outcome coding, separation, overlap and probability calibration.",),
    ),
    "poisson": (
        ("Nonnegative event counts have a correctly specified conditional mean and exposure.",),
        ("Check the observation window, exposure offset and extra zeros. Use the marginal variance-to-mean ratio only as a screen.",
         "Inspect the fitted Poisson Pearson chi-square / residual df or a recorded dispersion check. "
         "Overdispersion can understate model-based standard errors. Verify which covariance was used."),
    ),
    "negative_binomial": (
        ("Counts have a log-linked conditional mean and a justified dispersion model.",),
        ("Check the exposure offset and compare fit with Poisson on the same sample. "
         "Interpret count contrasts as associations unless the study design supports a causal interpretation.",),
    ),
    "ordinal_logit": (
        ("Outcome levels have a substantively meaningful order.", "The category cutoffs share a common slope."),
        ("Verify the level order, sparse categories and proportional odds.",),
    ),
    "multinomial_logit": (
        ("The response categories are unordered and mutually exclusive.", "The relative odds satisfy IIA."),
        ("Verify reference level, category support, separation and alternative-specific substitution.",),
    ),
    "quantile_regression": (
        ("The estimand is a conditional quantile effect, not a mean effect.",
         "Each quantile is a linear function of the chosen terms."),
        ("Compare adjacent quantile effects with bootstrap standard errors.",
         "Check sparse data at extreme quantiles and crossing fitted quantiles."),
    ),
    "linear_mixed_effects": (
        ("The outcome is continuous and the subject-level random-effect distribution suits the estimand.",),
        ("Check subjects per group, repeated visits, random-effects structure and singular or boundary fits.",),
    ),
    "panel_ols": (
        ("The target is a within-entity linear association.", "Within-unit covariate changes are conditionally exogenous."),
        ("Verify unique unit-period keys, within variation and time effects.", "Check within-unit dependence."),
    ),
    "iv_2sls": (
        ("The excluded instruments shift the endogenous regressors.", "Independence and exclusion require design evidence."),
        ("Check instrument rank, the first stage, weak-instrument diagnostics and robust confidence sets.",),
    ),
    "did": (
        ("The treated and comparison groups would have parallel untreated trends.", "There is no anticipation or spillover."),
        ("Verify common adoption, treatment×post support, pretrends and assignment-level clustering.",),
    ),
    "cs_did": (
        ("Cohorts follow parallel untreated trends with eligible controls.", "Treatment is absorbing with no anticipation."),
        ("Verify first exposure, never/not-yet-treated support and group-time ATT aggregation.",),
    ),
    "sa_did": (
        ("Cohort-specific counterfactual trends are parallel.", "Treatment is absorbing with no anticipation."),
        ("Check event-time support, the reference period, comparison cohort and interaction weights.",),
    ),
    "dcdh": (
        ("Switchers and valid non-switchers with the same baseline treatment have parallel counterfactual trends.",),
        ("Check the complete treatment path, available non-switchers, lag support and possible reversals.",),
    ),
    "survival_cox": (
        ("The target is a hazard ratio with proportional hazards.", "Censoring is conditionally independent."),
        ("Verify duration and event coding, risk sets, ties, delayed entry and proportional hazards.",),
    ),
    "time_series.ets": (
        ("The estimand is a conditional-mean forecast on a regular time grid.",),
        ("Check spacing and gaps, seasonal support, residual autocorrelation and forward validation.",),
    ),
    "time_series.arma_garch": (
        ("The target is conditional volatility of a suitably transformed regular series.",),
        ("Check stationarity, ARCH in residuals, variance persistence and forward validation.",),
    ),
}


def candidate(family: str, *, clustered: bool) -> dict:
    assumptions, checks = _GUIDANCE[family]
    if clustered:
        checks = (*checks, "Inspect cluster count, size imbalance and the assignment or sampling unit.")
    return {"family": family, "assumptions": list(assumptions), "checks": list(checks)}
