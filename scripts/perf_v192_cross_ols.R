# Base R worker for the intercept-inclusive, complete-case QR point estimate.
args <- commandArgs(trailingOnly = TRUE)
clock <- function() unname(proc.time()[["elapsed"]])
start <- clock()
data <- read.csv(args[1], check.names = FALSE, stringsAsFactors = FALSE,
                 na.strings = c("", "NA"), row.names = NULL)
read_time <- clock() - start
start <- clock()
columns <- args[-1]
selected <- data[, columns, drop = FALSE]
stopifnot(!anyDuplicated(names(data)), all(vapply(selected, is.numeric, logical(1))))
selected <- selected[complete.cases(selected), , drop = FALSE]
design <- cbind(Intercept = 1, as.matrix(selected[, -1, drop = FALSE]))
fit <- lm.fit(design, selected[[1]])
stopifnot(fit$rank == ncol(design), all(is.finite(fit$coefficients)))
fit_time <- clock() - start
cat(nrow(data), nrow(selected), fit$df.residual, read_time, fit_time,
    R.version.string, sep = "\t")
cat("\n")
for (name in names(fit$coefficients)) {
    cat(name, sprintf("%.17g", fit$coefficients[[name]]), sep = "\t")
    cat("\n")
}
