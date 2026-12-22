# QR55 certification: 29 of 55 tasks certified

| Task | Type | Reference | Verdict | Failed criterion | Why | Readings (python / R) |
|---|---|---|---|---|---|---|
| qrdata.006 | num | 1691 | certified |  | every reading reproduces the reference in R and Python | rows: 1691 / 1691 |
| qrdata.007 | mul | categorical | certified |  | every reading reproduces the reference in R and Python | dtype: categorical / categorical |
| qrdata.008 | mul | categorical | certified |  | every reading reproduces the reference in R and Python | dtype: categorical / categorical |
| qrdata.009 | mul | numerical | certified |  | every reading reproduces the reference in R and Python | dtype: numerical / numerical |
| qrdata.014 | mul | right skewed | certified |  | every reading reproduces the reference in R and Python | mean_vs_median: right skewed / right skewed; sample_skewness: right skewed / right skewed |
| qrdata.027 | mul | no | certified |  | every reading reproduces the reference in R and Python | chi2_plain: no / no; chi2_yates: no / no; fisher: no / no |
| qrdata.028 | num | 0.23 | certified |  | every reading reproduces the reference in R and Python | difference: 0.23 / 0.23 |
| qrdata.031 | mul | yes | certified |  | every reading reproduces the reference in R and Python | one_value_per_loan: yes / yes |
| qrdata.032 | num | 0.61 | certified |  | every reading reproduces the reference in R and Python | share: 0.61 / 0.61 |
| qrdata.033 | num | 0.095 | certified |  | every reading reproduces the reference in R and Python | share: 0.095 / 0.095 |
| qrdata.054 | num | 0.69 | certified |  | every reading reproduces the reference in R and Python | bins_inside_180_185: 0.69 / 0.69 |
| qrdata.068 | mul | smaller | certified |  | every reading reproduces the reference in R and Python | margin_scales_with_root_n: smaller / smaller |
| qrdata.070 | num | 0.006 | removed | 1 determinate | readings disagree with the reference: odds_ratio_log_wald_length, risk_ratio_log_wald_length | odds_ratio_log_wald_length: 0.313 / 0.313; risk_ratio_log_wald_length: 0.31 / 0.31; wald_difference_length: 0.006 / 0.006 |
| qrdata.079 | mul | no | certified |  | every reading reproduces the reference in R and Python | success_failure_10: no / no |
| qrdata.103 | num | 1.63 | removed | 1 determinate | readings disagree with the reference: used_paired | new_paired: 1.63 / 1.63; used_paired: 2.65 / 2.65 |
| qrdata.104 | num | 2.20 | removed | 1 determinate | readings disagree with the reference: used_paired | new_paired: 2.2 / 2.2; used_paired: 4.6 / 4.6 |
| qrdata.106 | num | 0.32 | removed | 2 reproduced twice | no reading reproduces the reference | new_paired: 0.33 / 0.33; used_paired: 6.88 / 6.88 |
| qrdata.108 | num | 0.019 | certified |  | every reading reproduces the reference in R and Python | paired_two_sided: 0.019 / 0.019 |
| qrdata.109 | mul | Type 1 Error | certified |  | every reading reproduces the reference in R and Python | paired_one_sided: Type 1 Error / Type 1 Error |
| qrdata.110 | mul | no | certified |  | every reading reproduces the reference in R and Python | paired_interval: no / no |
| qrdata.116 | mul | C | removed | 3 supported by the data | methods select pcalg_g2:r=a pair column is absent or constant, bnlearn_pc_stable:r=a pair column is absent or constant, pcalg_g2_path:r=a pair column is absent or constant, bnlearn_pc_stable_path:r=a pair column is absent or constant | pcalg_g2: - / a pair column is absent or constant; bnlearn_pc_stable: - / a pair column is absent or constant; pcalg_g2_path: - / a pair column is absent or constant; bnlearn_pc_stable_path: - / a pair column is absent or constant |
| qrdata.122 | mul | C | certified |  | every method selects the reference option under both readings | pcalg_g2: - / C; bnlearn_pc_stable: - / C; pcalg_g2_path: - / C; bnlearn_pc_stable_path: - / C |
| qrdata.171 | mul | B | certified |  | every method selects the reference option under both readings | pcalg_g2: - / B; bnlearn_pc_stable: - / B; pcalg_g2_path: - / B; bnlearn_pc_stable_path: - / B |
| qrdata.193 | mul | A | removed | 3 supported by the data | methods select pcalg_g2:r=no option, bnlearn_pc_stable:r=no option, pcalg_g2_path:r=no option, bnlearn_pc_stable_path:r=no option | pcalg_g2: - / no option; bnlearn_pc_stable: - / no option; pcalg_g2_path: - / no option; bnlearn_pc_stable_path: - / no option |
| qrdata.222 | mul | D | removed | 1 determinate | every method selects the reference as a direct edge, not as a directed path: direct_lingam:python=D, direct_lingam_path:python=B, pcalg_gauss:r=D, pcalg_gauss_path:r=no option | direct_lingam: D / -; direct_lingam_path: B / -; pcalg_gauss: - / D; pcalg_gauss_path: - / no option |
| qrdata.224 | mul | D | removed | 3 supported by the data | methods select direct_lingam:python=B, direct_lingam_path:python=B, pcalg_gauss:r=D, pcalg_gauss_path:r=no option | direct_lingam: B / -; direct_lingam_path: B / -; pcalg_gauss: - / D; pcalg_gauss_path: - / no option |
| qrdata.226 | mul | B | certified |  | every method selects the reference option under both readings | direct_lingam: B / -; direct_lingam_path: B / -; pcalg_gauss: - / B; pcalg_gauss_path: - / B |
| qrdata.239 | mul | D | removed | 1 determinate | every method selects the reference as a direct edge, not as a directed path: direct_lingam:python=D, direct_lingam_path:python=B, pcalg_gauss:r=D, pcalg_gauss_path:r=no option | direct_lingam: D / -; direct_lingam_path: B / -; pcalg_gauss: - / D; pcalg_gauss_path: - / no option |
| qrdata.248 | mul | D | removed | 1 determinate | options A and B name the same variable twice |  |
| qrdata.275 | mul | C | removed | 1 determinate | every method selects the reference as a direct edge, not as a directed path: direct_lingam:python=C, direct_lingam_path:python=A, pcalg_gauss:r=C, pcalg_gauss_path:r=no option | direct_lingam: C / -; direct_lingam_path: A / -; pcalg_gauss: - / C; pcalg_gauss_path: - / no option |
| qrdata.281 | mul | B | certified |  | every method selects the reference option under both readings | direct_lingam: B / -; direct_lingam_path: B / -; pcalg_gauss: - / B; pcalg_gauss_path: - / B |
| qrdata.283 | mul | C | removed | 3 supported by the data | methods select direct_lingam:python=A, direct_lingam_path:python=A, pcalg_gauss:r=A, pcalg_gauss_path:r=A | direct_lingam: A / -; direct_lingam_path: A / -; pcalg_gauss: - / A; pcalg_gauss_path: - / A |
| qrdata.309 | mul | B | removed | 3 supported by the data | methods select direct_lingam:python=B, direct_lingam_path:python=B, pcalg_gauss:r=A, pcalg_gauss_path:r=A | direct_lingam: B / -; direct_lingam_path: B / -; pcalg_gauss: - / A; pcalg_gauss_path: - / A |
| qrdata.312 | num | 4.02 | certified |  | every reading reproduces the reference in R and Python | aipw: 3.97 / 3.97; ipw: 4.03 / 4.03; ols_adjusted: 3.93 / 3.93; regression_imputation: 3.96 / 3.96 |
| qrdata.316 | num | 4.00 | removed | 1 determinate | readings disagree with the reference: ipw | aipw: 3.92 / 3.92; ipw: 3.88 / 3.88; ols_adjusted: 3.9 / 3.9; regression_imputation: 3.92 / 3.92 |
| qrdata.319 | num | 4.00 | certified |  | every reading reproduces the reference in R and Python | aipw: 3.93 / 3.93; ipw: 3.91 / 3.91; ols_adjusted: 3.93 / 3.93; regression_imputation: 3.95 / 3.95 |
| qrdata.322 | num | 4.00 | removed | 1 determinate | readings disagree with the reference: ipw | aipw: 3.9 / 3.9; ipw: 3.85 / 3.85; ols_adjusted: 3.91 / 3.91; regression_imputation: 3.92 / 3.92 |
| qrdata.323 | num | 4.34 | removed | 1 determinate | readings disagree with the reference: aipw, ols_adjusted, regression_imputation | aipw: 4.13 / 4.13; ipw: 4.21 / 4.21; ols_adjusted: 3.91 / 3.91; regression_imputation: 4.11 / 4.11 |
| qrdata.327 | num | 4.00 | removed | 1 determinate | readings disagree with the reference: ipw | aipw: 4.03 / 4.03; ipw: 4.13 / 4.13; ols_adjusted: 3.96 / 3.96; regression_imputation: 3.99 / 3.99 |
| qrdata.343 | num | 0.025 | removed | 2 reproduced twice | no reading reproduces the reference | aipw: 0.007 / 0.007; ipw: 0.01 / 0.01; ols_adjusted: 0.017 / 0.017; regression_imputation: 0.02 / 0.02 |
| qrdata.349 | num | 0.075 | removed | 2 reproduced twice | no reading reproduces the reference | aipw: 0.053 / 0.053; ipw: 0.06 / 0.06; ols_adjusted: 0.059 / 0.059; regression_imputation: 0.062 / 0.062 |
| qrdata.351 | num | 0.073 | removed | 1 determinate | readings disagree with the reference: aipw, ols_adjusted, regression_imputation | aipw: 0.063 / 0.063; ipw: 0.072 / 0.072; ols_adjusted: 0.062 / 0.062; regression_imputation: 0.065 / 0.065 |
| qrdata.352 | num | -4.91 | certified |  | every reading reproduces the reference in R and Python | ols: -4.91 / -4.91 |
| qrdata.354 | num | 4.11% | removed | 1 determinate | readings disagree with the reference: log_wage_with_hours_100b | log_hourly_100b: 4.11% / 4.11%; log_hourly_exp: 4.20% / 4.20%; log_wage_with_hours_100b: 4.35% / 4.35% |
| qrdata.355 | num | 4.90 | removed | 2 reproduced twice | no reading reproduces the reference | log_predicted_at_12: 18.74 / 18.74; one_year_slope: 1.22 / 1.22; predicted_hourly_at_12: 20.53 / 20.53; twelve_years_slope: 14.66 / 14.66 |
| qrdata.356 | num | 4.43 | removed | 1 determinate | readings disagree with the reference: risk_score, unadjusted | credit_limit: 4.41 / 4.41; credit_limit_and_risk_score: 4.43 / 4.43; risk_score: 2.45 / 2.45; unadjusted: -0.62 / -0.62 |
| qrdata.360 | mul | no | certified |  | every reading reproduces the reference in R and Python | agreement_is_post_treatment: no / no |
| qrdata.364 | mul | B | certified |  | every reading reproduces the reference in R and Python | iv_wald_vs_regression: B / B |
| qrdata.368 | num | 6.52 | certified |  | every reading reproduces the reference in R and Python | interaction_ols: 6.52 / 6.52; two_by_two: 6.52 / 6.52 |
| qrdata.374 | num | -19.51 | certified |  | every reading reproduces the reference in R and Python | convex_weights_pre_cigsale: -19.51 / -19.51 |
| qrdata.380 | num | 0.048 | removed | 1 determinate | readings disagree with the reference: after_pooled, before_per_restaurant, before_pooled | after_per_restaurant: 0.048 / 0.048; after_pooled: 0.023 / 0.023; before_per_restaurant: -0.013 / -0.013; before_pooled: -0.057 / -0.057 |
| qrdata.381 | num | 0.032 | removed | 2 reproduced twice | no reading reproduces the reference | after_per_restaurant: 0.031 / 0.031; after_pooled: 0.008 / 0.008; before_per_restaurant: -0.037 / -0.037; before_pooled: -0.067 / -0.067 |
| qrdata.390 | num | 0.433 | certified |  | every reading reproduces the reference in R and Python | two_party_share_gap: 0.433 / 0.433 |
| qrdata.397 | num | 0.851 | certified |  | every reading reproduces the reference in R and Python | r_squared: 0.851 / 0.851 |
| qrdata.403 | num | 0.022 | removed | 1 determinate | readings disagree with the reference: literal_all_nodes, reachable_only | literal_all_nodes: 0.0 / 0; reachable_only: 0.033 / 0.033; unreachable_at_n: 0.022 / 0.022 |
