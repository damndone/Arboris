# Base R worker for the intercept-inclusive, complete-case QR point estimate.
args <- commandArgs(trailingOnly = TRUE)
clock <- function() unname(proc.time()[["elapsed"]])
method <- args[1]
args <- args[-1]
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
if (method == "hc3") {
    qr <- fit$qr
    leverage <- rowSums(qr.Q(qr)^2)
    scores <- design * (fit$residuals / (1 - leverage))
    bread <- chol2inv(qr.R(qr))
    pivot <- order(qr$pivot)
    bread <- bread[pivot, pivot, drop = FALSE]
    se <- sqrt(diag(bread %*% crossprod(scores) %*% bread))
    names(se) <- colnames(design)
}
fit_time <- clock() - start
cat(nrow(data), nrow(selected), fit$df.residual, read_time, fit_time,
    R.version.string, sep = "\t")
cat("\n")
for (name in names(fit$coefficients)) {
    cat(name, sprintf("%.17g", fit$coefficients[[name]]), sep = "\t")
    if (method == "hc3") cat("\t", sprintf("%.17g", se[[name]]), sep = "")
    cat("\n")
}
