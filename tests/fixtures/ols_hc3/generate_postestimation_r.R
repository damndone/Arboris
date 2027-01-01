# R references for tests on an HC3 fit and for pooling HC3 fits across imputations.
# Run from the worktree root. Data: the postestimation and multiple_imputation fixtures.
suppressMessages({library(sandwich); library(car); library(marginaleffects); library(mice); library(jsonlite)})
d <- read.csv("tests/fixtures/postestimation/data.csv")
fit <- lm(y ~ x1 + x2 + x3, d); V <- vcovHC(fit, type = "HC3")
wald <- function(h) { r <- linearHypothesis(fit, h, test = "F", vcov. = V)[2, ]
  list(distribution = "F", statistic = r[["F"]], df_num = r[["Df"]], df_den = r[["Res.Df"]], p_value = r[["Pr(>F)"]]) }
delta <- function(e) { r <- deltaMethod(fit, e, vcov. = V); list(estimate = r[["Estimate"]], std_error = r[["SE"]]) }
pick <- function(x) { x <- data.frame(x)
  setNames(lapply(seq_len(nrow(x)), function(i) list(estimate = x$estimate[i], std_error = x$std.error[i])), x$term) }
post <- list(wald_joint = wald(c("x1 = 0", "x2 = 0")), wald_shifted = wald("x1 - x2 = 1"),
  lincom = delta("x1 + 2*x2 - 0.5"), nlcom = delta("x1 / x2"),
  margins = list(average = pick(avg_slopes(fit, variables = c("x1", "x2"), vcov = V)),
                 at_means = pick(slopes(fit, variables = c("x1", "x2"), newdata = "mean", vcov = V))))
m <- 5
fits <- lapply(seq_len(m), function(i) lm(y ~ x1 + x2 + x3, read.csv(sprintf("tests/fixtures/multiple_imputation/imputed_%d.csv", i))))
w <- do.call(rbind, lapply(fits, function(f) data.frame(term = names(coef(f)), estimate = unname(coef(f)),
  std.error = unname(sqrt(diag(vcovHC(f, type = "HC3")))))))
dfcom <- df.residual(fits[[1]])
p <- mice:::pool.vector(w, dfcom = dfcom, custom.t = NULL, rule = "rubin1987")
terms <- list()
for (j in seq_len(nrow(p))) {
  term <- as.character(p$term[j]); if (term == "(Intercept)") term <- "Intercept"
  se <- sqrt(p$t[j]); t <- p$estimate[j] / se; q <- qt(.975, p$df[j])
  terms[[term]] <- list(estimate = p$estimate[j], ubar = p$ubar[j], b = p$b[j], t = p$t[j], std_error = se, df = p$df[j],
    riv = p$riv[j], lambda = p$lambda[j], fmi = p$fmi[j], statistic = t, p_value = 2 * pt(-abs(t), p$df[j]),
    ci_lower = p$estimate[j] - q * se, ci_upper = p$estimate[j] + q * se)
}
groups <- read.csv("tests/fixtures/by_group/data.csv"); groups$region <- factor(groups$region)
joint <- lm(y ~ region * (x1 + x2), groups); terms_by_region <- grep("^region", names(coef(joint)), value = TRUE)
differ <- function(keep) { r <- linearHypothesis(joint, keep, test = "F", vcov. = vcovHC(joint, type = "HC3"))[2, ]
  list(statistic = r[["F"]], df_num = r[["Df"]], df_den = r[["Res.Df"]], p_value = r[["Pr(>F)"]]) }
by_group <- list(all = differ(terms_by_region), x1 = differ(grep(":x1$", terms_by_region, value = TRUE)),
  x2 = differ(grep(":x2$", terms_by_region, value = TRUE)))
writeLines(toJSON(list(software = paste(R.version.string, "sandwich", packageVersion("sandwich"), "car", packageVersion("car"),
  "marginaleffects", packageVersion("marginaleffects"), "mice", packageVersion("mice")),
  postestimation = post, pooling = list(dfcom = dfcom, terms = terms), by_group = by_group),
  digits = NA, auto_unbox = TRUE, pretty = TRUE), "tests/fixtures/ols_hc3/reference_postestimation_r.json")
