args <- commandArgs(trailingOnly = TRUE)
d <- read.csv(args[1])
options(digits = 17)
for (outcome in c("three", "five")) for (link in c("logit", "probit")) {
    d$y <- ordered(d[[outcome]])
    control <- ordinal::clm.control(gradTol = 1e-12, maxIter = 200)
    fit <- function(formula) ordinal::clm(formula, data = d, link = link, control = control)
    m <- fit(y ~ x + z)
    reduced <- fit(y ~ x)
    empty <- fit(y ~ 1)
    ll <- as.numeric(logLik(m))
    ll0 <- as.numeric(logLik(empty))
    lr <- 2 * (ll - ll0)
    delta <- 2 * (ll - as.numeric(logLik(reduced)))
    summary <- c(llf = ll, llnull = ll0, llr = lr, llr_pvalue = pchisq(lr, 2, lower.tail = FALSE),
                 aic = AIC(m), bic = BIC(m), pseudo_r2 = 1 - ll / ll0,
                 reduced_llf = as.numeric(logLik(reduced)), lr = delta, lr_p = pchisq(delta, 1, lower.tail = FALSE))
    estimates <- c(m$beta, m$alpha)
    errors <- sqrt(diag(vcov(m)))[names(estimates)]
    cat(outcome, link, sprintf("%.17g", c(summary, estimates, errors)), "\n")
}
