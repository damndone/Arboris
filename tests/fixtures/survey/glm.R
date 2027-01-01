suppressPackageStartupMessages(library(survey))
data <- read.csv(commandArgs(TRUE)[1], check.names=FALSE)
args <- commandArgs(TRUE)
if (length(args)>1) source(file.path(args[2], "glm_check.R"))
lonely <- c("certainty", "remove", "adjust", "average")
replicates <- c(jackknife="jk", brr="br", provided="rw", bootstrap="bs")
links <- list(logit=quasibinomial(), probit=quasibinomial("probit"), poisson=quasipoisson())
output <- function(case, model, b, v, df, file="") {
    se <- sqrt(diag(v))
    for (i in seq_along(b)) {
        cat(case, model, i, df, sprintf("%.17g", c(b[i], se[i], 2 * pt(-abs(b[i]/se[i]), df),
            b[i] + qt(c(.025, .975), df) * se[i])), "\n", file=file, append=TRUE)
    }
}
for (case in c("full", "domain", "equal", "strata", "psu", "fpc", "exposure", lonely, names(replicates))) {
    d <- data[, 1:11]
    if (case == "equal") d$weight <- 1
    if (case %in% lonely) d <- subset(d, psu != tail(psu, 1))
    options(survey.lonely.psu=if (case %in% lonely) case else "fail")
    if (case %in% names(replicates)) {
        repw <- as.matrix(data[, grep(paste0("^", replicates[case], "[0-9]+$"), names(data))])
        scale <- if (case == "jackknife") .5 else 1 / ncol(repw)
        design <- svrepdesign(type="other", data=d, weights=~weight, repweights=repw, combined.weights=TRUE,
                              scale=scale, rscales=rep(1, ncol(repw)), mse=FALSE, degf=8)
    } else {
        design <- svydesign(ids=if (case=="strata") ~1 else ~psu, weights=~weight,
                            strata=if (case=="psu") NULL else ~stratum, nest=TRUE,
                            fpc=if (case=="fpc") ~fpc else NULL, data=d)
        if (case=="domain") design <- subset(design, subpop==1)
    }
    for (model in names(links)) {
        if (case=="exposure" && model!="poisson") next
        f <- if (case=="exposure") visits ~ x1 + x2 + offset(log(duration)) else if (model=="poisson") visits ~ x1 + x2 else chosen ~ x1 + x2
        fit <- if (case %in% names(replicates)) {
            svyglm(f, design, family=links[[model]], control=glm.control(epsilon=1e-14, maxit=200), return.replicates=TRUE)
        } else {
            svyglm(f, design, family=links[[model]], control=glm.control(epsilon=1e-14, maxit=200))
        }
        df <- df.residual(fit)
        stopifnot(df==degf(design)-2)
        output(case, model, coef(fit), vcov(fit), df)
        if (model=="probit" && !case %in% names(replicates)) {
            z <- model.matrix(fit)
            eta <- fit$linear.predictors
            sign <- 2 * fit$y - 1
            ratio <- dnorm(eta)/pnorm(sign * eta)
            w <- as.vector(weights(design))
            info <- crossprod(z, z * (w * ratio * (ratio + sign * eta)))
            influence <- (z * (sign * ratio)) %*% solve(info)
            total <- svytotal(influence, design)
            output(case, "observed", coef(fit), vcov(total), df)
        }
        if (length(args)>1) verify(case, model, design, fit, f, args[3])
    }
}
