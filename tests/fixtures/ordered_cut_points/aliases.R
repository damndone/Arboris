d <- read.csv(commandArgs(trailingOnly = TRUE)[1])
u <- round(d$x * 256)
for (kind in c("plain", "shift", "scale", "both", "fixed", "mix", "free")) {
    a <- switch(kind, shift = u + 2^43, both = u + 2^36, u)
    b <- switch(kind, shift = u - 8, scale = 2^-55 * u, both = 2^40 * (u - 8),
                fixed = rep(-1e17, length(u)), mix = 3 * u - 5 * d$z + 1, free = d$x, 2 * u)
    A <- cbind(a, d$z, b)
    centered <- scale(A, scale = FALSE)
    A <- sweep(A, 2, A[1, ], "-")
    message(kind, " centering discrepancy ", max(abs(colMeans(centered))),
            " mean-centered rank ", qr(scale(centered, center = FALSE, scale = pmax(apply(abs(centered), 2, max), .Machine$double.xmin)))$rank)
    A <- sweep(A, 2, pmax(apply(abs(A), 2, max), .Machine$double.xmin), "/")
    rank <- qr(A)$rank
    indeterminate <- vapply(1:3, function(j) qr(A[, -j])$rank == rank, logical(1))
    cat(kind, rank, as.integer(indeterminate), "\n")
}
d$y <- ordered(d$three)
d$twice <- 2 * d$x
for (link in c("logit", "probit")) {
    fit <- ordinal::clm(y ~ x + z + twice, data = d, link = link,
                        control = ordinal::clm.control(gradTol = 1e-12, maxIter = 200))
    cat(link, sum(is.na(fit$beta)), sprintf("%.17g", as.numeric(logLik(fit))), "\n")
}
