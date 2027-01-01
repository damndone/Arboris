#!/usr/bin/env Rscript
# Reference values for method version 2 of ordered logit, whose cut points are the cut points themselves.
# They come from ordinal::clm, so they do not repeat the MASS::polr values of oracle.json.
#
# Run from the worktree root:
#   Rscript tests/fixtures/v186_families/generate_oracle_v2.R

source("tests/fixtures/_r_oracle_env.R")
require_oracle_packages(c("ordinal", "jsonlite"))

fixture_dir <- "tests/fixtures/v186_families"
frame <- read.csv(file.path(fixture_dir, "families.csv"))
frame$rating <- factor(frame$rating, levels = c("low", "mid", "high"), ordered = TRUE)
fit <- ordinal::clm(rating ~ x1 + x2 + grp, data = frame, link = "logit",
                    control = ordinal::clm.control(gradTol = 1e-12))
errors <- sqrt(diag(vcov(fit)))

jsonlite::write_json(
  list(
    method_version = 2,
    environment = within(oracle_environment(c("ordinal", "jsonlite")), rm(lib_paths)),
    ordinal_logit = list(
      coefficients = as.list(fit$beta),
      thresholds = as.list(fit$alpha),
      std_errors = as.list(errors[names(fit$beta)]),
      threshold_std_errors = as.list(errors[names(fit$alpha)]),
      log_likelihood = as.numeric(logLik(fit)),
      n_obs = as.integer(nobs(fit))
    )
  ),
  file.path(fixture_dir, "oracle_v2.json"),
  auto_unbox = TRUE, digits = 16, pretty = TRUE, na = "null"
)
