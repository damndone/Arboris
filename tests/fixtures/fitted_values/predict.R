args <- commandArgs(trailingOnly = TRUE)
options(digits = 17)
nb1 <- function(d) {
    X <- model.matrix(~ x1 + x2, d)
    score <- function(b) {
        delta <- exp(b[4])
        mu <- as.vector(exp(X %*% b[1:3]))
        size <- mu / delta
        index <- size * (digamma(size + d$y) - digamma(size) - log1p(delta))
        c(crossprod(X, index), sum((d$y - mu) / (1 + delta) - index))
    }
    b <- c(coef(glm(y ~ x1 + x2, d, family = poisson())), 0)
    for (i in 1:30) {
        s <- score(b)
        if (max(abs(s)) < 1e-10) break
        b <- b - solve(numDeriv::jacobian(score, b), s)
    }
    stopifnot(max(abs(score(b))) < 1e-10)
    xb <- as.vector(X %*% b[1:3])
    mean <- exp(xb)
    list(beta = b[1:3], xb = xb, mean = mean, residual = d$y - mean)
}
estimate <- function(case, d) {
    if (case == "nb1") return(nb1(d))
    control <- glm.control(epsilon = 1e-14, maxit = 1000)
    d$selected <- as.numeric(d$y > 1)
    d$duration <- 0.5 + abs(d$x1)
    fit <- switch(case,
        logit = glm(selected ~ x1 + x2, d, family = binomial("logit"), control = control),
        probit = glm(selected ~ x1 + x2, d, family = binomial("probit"), control = control),
        poisson = glm(y ~ x1 + x2, d, family = poisson(), control = control),
        rate = glm(y ~ x1 + x2 + offset(log(duration)), d, family = poisson(), control = control),
        nb2 = MASS::glm.nb(y ~ x1 + x2, data = d, control = control),
        fixed = glm(y ~ x1 + x2, d, family = MASS::negative.binomial(2), control = control))
    stopifnot(fit$converged)
    list(beta = coef(fit), xb = predict(fit, type = "link"), mean = predict(fit, type = "response"),
         residual = residuals(fit, type = "response"))
}
for (case in c("logit", "probit", "poisson", "rate", "nb2", "nb1", "fixed")) {
    d <- read.csv(file.path(args[1], if (case == "nb1") "nb1.csv" else "nb2.csv"))
    values <- estimate(case, d)
    columns <- as.matrix(data.frame(values[c("xb", "mean", "residual")]))
    cat(case, sprintf("%.17g", c(values$beta, colMeans(columns), colMeans(columns^2))), "\n")
    writeLines(apply(columns, 1, function(v) paste(sprintf("%.17g", v), collapse = " ")), paste0(case, "-r.txt"))
}
