suppressPackageStartupMessages(library(survey))
d <- read.csv(commandArgs(TRUE)[1])
for (case in c("strata", "psu", "both")) {
    design <- svydesign(ids=if (case == "strata") ~1 else ~psu,
                        strata=if (case == "psu") NULL else ~stratum, nest=TRUE,
                        weights=~I(rep(1, nrow(d))), data=d)
    model <- svyglm(y ~ x1 + x2, design)
    df <- degf(design)
    table <- coef(summary(model, df.resid=df))
    for (i in seq_len(nrow(table))) {
        cat(case, i, df, sprintf("%.17g", c(table[i, c(1, 2, 4)],
            table[i, 1] + qt(c(.025, .975), df) * table[i, 2])), "\n")
    }
}
