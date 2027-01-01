# R references for the count parts, from the definitions of the densities. Run from this directory:
#   Rscript generate_reference.R > reference_r.json
suppressMessages(library(numDeriv))
data <- read.csv("counts.csv")
count <- model.matrix(~ x1 + x2 + g, data)
zero <- model.matrix(~ x1 + g, data)
solve_for <- function(start, negative) {
  fit <- list(par = start)
  for (round in 1:3) {
    fit <- optim(fit$par, negative, function(p) grad(negative, p), method = "BFGS", control = list(maxit = 1000, reltol = 1e-15))
  }
  for (round in 1:4) fit$par <- fit$par - solve(hessian(negative, fit$par), grad(negative, fit$par))
  list(estimate = unname(fit$par), standard_error = unname(sqrt(diag(solve(hessian(negative, fit$par))))),
       log_likelihood = -negative(fit$par))
}
inflated <- function(p) {
  y <- data$zip
  share <- plogis(zero %*% p[1:3])
  mean <- exp(count %*% p[4:7])
  -sum(log(share * (y == 0) + (1 - share) * dpois(y, mean)))
}
truncated <- function(name, dispersed) {
  y <- data[[name]]
  rows <- y > 0
  function(p) {
    mean <- exp(count[rows, ] %*% p[1:4])
    if (dispersed) {
      size <- exp(-p[5])
      return(-sum(dnbinom(y[rows], size = size, mu = mean, log = TRUE) - log1p(-dnbinom(0, size = size, mu = mean))))
    }
    -sum(dpois(y[rows], mean, log = TRUE) - log(-expm1(-mean)))
  }
}
begin <- function(name) coef(glm(data[[name]] ~ x1 + x2 + g, poisson, data, subset = data[[name]] > 0))
results <- list(
  zero_inflated_poisson = solve_for(c(-0.5, 0, 0, begin("zip")), inflated),
  hurdle_poisson = solve_for(begin("hurdle_poisson"), truncated("hurdle_poisson", FALSE)),
  hurdle_negative_binomial = solve_for(c(begin("hurdle_negative_binomial"), -0.5), truncated("hurdle_negative_binomial", TRUE))
)
write_numbers <- function(x) paste0("[", paste(sprintf("%.17g", x), collapse = ", "), "]")
cat("{\n")
for (name in names(results)) {
  parts <- vapply(names(results[[name]]), function(key) sprintf('    "%s": %s', key, write_numbers(results[[name]][[key]])), "")
  cat(sprintf('  "%s": {\n%s\n  },\n', name, paste(parts, collapse = ",\n")))
}
cat(sprintf('  "source": "%s, numDeriv %s"\n}\n', R.version.string, packageVersion("numDeriv")))
