# R survey reference for the stratified bootstrap (type "subbootstrap"). Run from this directory:
#   Rscript generate_bootstrap_oracle.R > oracle_bootstrap.json
suppressMessages(library(survey))
set.seed(20260805)
data <- read.csv("design.csv")
design <- svydesign(ids = ~psu, strata = ~stratum, weights = ~weight, data = data, nest = TRUE)
replicates <- as.svrepdesign(design, type = "subbootstrap", replicates = 20000)
fits <- list(gaussian = svyglm(y ~ x1 + x2, replicates), poisson = svyglm(round(abs(y)) ~ x1 + x2, replicates, family = quasipoisson()))
units <- 5
drawn <- subbootweights(rep(1, units), 1:units, 200)$repweights
drawn <- if (inherits(drawn, "repweights_compressed")) as.matrix(drawn) else drawn
numbers <- function(x) paste0("[", paste(sprintf("%.17g", x), collapse = ", "), "]")
cat("{\n")
for (name in names(fits)) cat(sprintf('  "%s": %s,\n', name, numbers(sqrt(diag(vcov(fits[[name]]))))))
cat(sprintf('  "replicates": 20000,\n  "factors_of_five_units": %s,\n  "source": "%s, survey %s"\n}\n',
            numbers(sort(unique(as.vector(drawn)))), R.version.string, packageVersion("survey")))
