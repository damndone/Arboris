suppressPackageStartupMessages(library(survey))
source_data <- read.csv(commandArgs(TRUE)[1])
links <- list(logit=quasibinomial(), probit=quasibinomial("probit"), poisson=quasipoisson())
for (lost in c(FALSE, TRUE)) {
    d <- source_data
    d$sector <- 1
    if (lost) {
        d$sector[1] <- 2
        d$x1[1] <- NA
    }
    d <- subset(d, !is.na(x1))
    d$sector <- factor(d$sector)
    design <- svydesign(ids=~psu, weights=~weight, strata=~stratum, nest=TRUE, data=d)
    for (model in names(links)) {
        f <- if (model=="poisson") visits ~ x1 + sector else chosen ~ x1 + sector
        reason <- tryCatch({
            svyglm(f, design, family=links[[model]])
            "fit"
        }, error=function(e) conditionMessage(e))
        stopifnot(nlevels(d$sector)==1, grepl("contrasts", reason, fixed=TRUE))
        cat(model, nrow(d), reason, "\n")
    }
}
