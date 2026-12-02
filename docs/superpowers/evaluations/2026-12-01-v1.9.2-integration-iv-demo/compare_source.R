# Independent same-case check using only base R and the original CSV.
args <- commandArgs(trailingOnly = TRUE)
stopifnot(length(args) == 1L)
d <- read.csv(args[[1L]])
stopifnot(nrow(d) == 1500L, !anyNA(d))
x <- model.matrix(~ mother_educ + experience + education, data = d)
z <- model.matrix(~ mother_educ + experience + near_college, data = d)
y <- d$log_wage
sandwich <- function(inverse, design, residual) {
  inverse %*% crossprod(design * as.vector(residual)) %*% t(inverse)
}
ols_inverse <- solve(crossprod(x))
ols <- ols_inverse %*% crossprod(x, y)
n <- nrow(x)
k <- ncol(x)
ols_vcov <- n / (n - k) * sandwich(ols_inverse, x, y - x %*% ols)
iv_inverse <- solve(crossprod(z, x))
iv <- iv_inverse %*% crossprod(z, y)
iv_vcov <- sandwich(iv_inverse, z, y - x %*% iv)
first_inverse <- solve(crossprod(z))
first <- first_inverse %*% crossprod(z, d$education)
first_vcov <- sandwich(first_inverse, z, d$education - z %*% first)
wald <- first["near_college", 1L]^2 / first_vcov["near_college", "near_college"]
actual <- c(ols_education = ols["education", 1L],
            ols_hc1_se = sqrt(ols_vcov["education", "education"]),
            iv_education = iv["education", 1L],
            iv_robust_se = sqrt(iv_vcov["education", "education"]),
            first_stage_wald_chi2_1 = wald)
expected <- c(0.14096218564234803, 0.00521910958400254,
              0.08966771278173269, 0.016200791504181866, 205.62096537495765)
print(actual, digits = 15)
stopifnot(all(abs(actual - expected) <= 1e-10))
