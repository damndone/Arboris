# Cut points of ordered logit and probit fits, from two R packages with different optimisers.
#   Rscript tests/fixtures/ordered_cut_points/generate_oracle.R
source("tests/fixtures/_r_oracle_env.R")
require_oracle_packages("MASS", "ordinal", "jsonlite")
set.seed(20261228)
n <- 700
folder <- "tests/fixtures/ordered_cut_points"
frame <- data.frame(x = round(rnorm(n), 6), z = round(runif(n, -2, 2), 6))
latent <- 0.8 * frame$x - 0.5 * frame$z + rlogis(n)
frame$three <- findInterval(latent, c(-1, 2.5)) + 1
frame$five <- findInterval(latent, c(-2.2, -1, 0.3, 1.8)) + 1
write.csv(frame, file.path(folder, "ordered.csv"), row.names = FALSE)
stated <- function(estimates, errors, names) {
  names(estimates) <- names(errors) <- sub("|", "/", names, fixed = TRUE)
  list(estimate = as.list(estimates), std_error = as.list(errors))
}
fits <- list()
for (outcome in c("three", "five")) for (link in c("logit", "probit")) {
  data <- transform(frame, g = factor(frame[[outcome]], ordered = TRUE))
  polr <- MASS::polr(g ~ x + z, data = data, method = if (link == "logit") "logistic" else "probit", Hess = TRUE,
                     control = list(reltol = 1e-15, maxit = 1000))
  table <- coef(summary(polr))
  clm <- ordinal::clm(g ~ x + z, data = data, link = link, control = ordinal::clm.control(gradTol = 1e-12))
  exact <- coef(summary(clm))
  fits[[paste(outcome, link)]] <- list(polr = stated(table[, 1], table[, 2], rownames(table)),
                                       clm = stated(exact[, 1], exact[, 2], rownames(exact)))
}
jsonlite::write_json(fits, file.path(folder, "oracle.json"), auto_unbox = TRUE, digits = 15, pretty = TRUE)
