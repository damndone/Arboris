# R sandwich HC3 with t(N - K), over every setting OLS offers.
library(sandwich); library(jsonlite)
here <- dirname(sub("--file=", "", grep("--file=", commandArgs(FALSE), value = TRUE)))
d <- read.csv(file.path(here, "data.csv")); d$g <- factor(d$g)
report <- function(fit) {
  V <- vcovHC(fit, type = "HC3"); b <- coef(fit)[!is.na(coef(fit))]; V <- V[names(b), names(b)]; df <- df.residual(fit)
  se <- sqrt(diag(V)); t <- b / se; q <- names(b)[-1]
  F <- drop(t(b[q]) %*% solve(V[q, q], b[q])) / length(q)
  list(terms = names(b), estimate = unname(b), std_error = unname(se), t = unname(t),
       p_value = unname(2 * pt(-abs(t), df)), ci_low = unname(b - qt(.975, df) * se), ci_high = unname(b + qt(.975, df) * se),
       df = df, nobs = nobs(fit), vcov = unname(V), F = F, F_p = pf(F, length(q), df, lower.tail = FALSE))
}
full <- d[complete.cases(d[c("y", "x1", "x2")]), ]
cases <- list(
  numeric = lm(y ~ x1 + x2, d), categorical = lm(y ~ x1 + x2 + g, d),
  frequency = lm(y ~ x1 + x2 + g, full[rep(seq_len(nrow(full)), full$fw), ]),
  analysis = lm(y ~ x1 + x2 + g, d, weights = aw), omitted = lm(y ~ x1 + x2 + x3, d),
  near_collinear = lm(y ~ x1 + near + x2, d), small = lm(y ~ x1 + x2, d[1:12, ]))
writeLines(toJSON(list(software = paste(R.version.string, "sandwich", packageVersion("sandwich")),
  cases = lapply(cases, report)), digits = NA, auto_unbox = TRUE, pretty = TRUE), file.path(here, "reference_r.json"))
