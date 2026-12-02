# Emit one row per coefficient, covariance cell and joint test for comparison.
# Args: verified wage CSV, checked-in two-endogenous fixture CSV.
args <- commandArgs(trailingOnly = TRUE)
stopifnot(length(args) == 2L)
options(digits = 17)
emit <- function(case, target, field, x) {
  for (value in x) cat(sprintf("%s\t%s\t%s\t%.17g\n", case, target, field, value))
}
compare <- function(case, frame, targets, controls, instruments) {
  x <- model.matrix(reformulate(c(controls, instruments)), data = frame)
  for (target in targets) {
    fit <- lm.fit(x, frame[[target]])
    stopifnot(fit$rank == ncol(x))
    bread <- solve(crossprod(x))
    cov <- bread %*% crossprod(x * fit$residuals) %*% bread
    tested <- match(instruments, colnames(x))
    b <- fit$coefficients[tested]
    w <- drop(crossprod(b, solve(cov[tested, tested, drop = FALSE], b)))
    emit(case, target, "coef", fit$coefficients)
    emit(case, target, "se", sqrt(diag(cov)))
    emit(case, target, "cov", as.vector(t(cov)))
    emit(case, target, "wald", w)
    emit(case, target, "p", pchisq(w, length(tested), lower.tail = FALSE))
  }
}
wage <- read.csv(args[1])
stopifnot(nrow(wage) == 1500, !anyNA(wage))
compare("wage", wage, "education", c("mother_educ", "experience"), "near_college")
multi <- read.csv(args[2])[1:40, ]
multi$y[2] <- NA
multi$xe2[4] <- NA
compare("multi", na.omit(multi), c("xe1", "xe2"), "x1", c("z2", "z1"))
