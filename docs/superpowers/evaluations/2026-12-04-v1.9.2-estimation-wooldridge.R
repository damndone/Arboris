d <- head(read.csv("tests/fixtures/fast_engine_iv/data.csv"), 64)[-5, ]
z <- model.matrix(~w + z2 + z1 + z3, d)
for (targets in list("d1", c("d2", "d1"))) {
    D <- as.matrix(d[, targets, drop=FALSE])
    residuals <- lm.fit(z, D)$residuals
    X <- cbind(1, d$w, D, residuals)
    aux <- lm.fit(X, d$y)
    bread <- solve(crossprod(X))
    V <- bread %*% crossprod(X * aux$residuals) %*% bread
    selected <- tail(seq_len(ncol(X)), length(targets))
    b <- aux$coefficients[selected]
    W <- as.numeric(crossprod(b, solve(V[selected, selected, drop=FALSE], b)))
    cat(sprintf("%d %.17g %.17g\n", length(targets), W, pchisq(W, length(targets), lower.tail=FALSE)))
}
