options(digits=17)
for (unit in c(1e16, 2^58)) {
    i <- seq_len(60)
    x <- i - ifelse(unit == 1e16, 0, 30)
    y <- 5 + 2*i + ((i-1) %% 3 - 1)*.3
    model <- lm(y ~ x)
    transform <- diag(c(1, 1/unit))
    covariance <- transform %*% sandwich::vcovHC(model, type="HC3") %*% transform
    cat(unit, transform %*% coef(model), sqrt(diag(covariance)), covariance, "\n")
}
stopifnot(2^60 - 1 == 2^60)
