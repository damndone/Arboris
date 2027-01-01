#!/usr/bin/env Rscript
# Reference effects for panels in which some cohort-by-period effects are not identified.
# Run from the repository root: Rscript tests/fixtures/sa_identification/generate_oracle.R
# fixest keeps a basis of the collinear cells and reports values that depend on which cells it removed. A cell is
# identified when two opposite column orders give the same coefficient, so both orders are fitted here.
suppressMessages({library(fixest); library(jsonlite)})
here <- "tests/fixtures/sa_identification"
panel <- read.csv(file.path(here, "panel.csv"))
unseen <- list(
  complete = function(d) rep(FALSE, nrow(d)),
  no_reference_year = function(d) d$cohort %in% 2006 & d$year == 2005,
  part_of_cohort_has_reference = function(d) d$cohort %in% 2006 & d$year == 2005 & d$unit %% 8 != 2,
  year_of_one_cohort = function(d) d$year == 2009 & !(d$cohort %in% 2006),
  year_of_two_cohorts = function(d) d$year == 2009 & !(d$cohort %in% c(2004, 2006)),
  late_years_of_treated = function(d) d$year >= 2008 & is.na(d$cohort),
  separate_controls = function(d) (is.na(d$cohort) & d$year >= 2005) | (!is.na(d$cohort) & d$cohort == 2003 & d$year < 2005))
fit <- function(d, decreasing) {
  since <- d$year - d$cohort
  cells <- unique(data.frame(g = d$cohort, e = since)[!is.na(since) & since != -1, ])
  cells <- cells[order(cells$e, cells$g, decreasing = decreasing), ]
  design <- sapply(seq_len(nrow(cells)), function(j) as.numeric(d$cohort %in% cells$g[j] & since %in% cells$e[j]))
  colnames(design) <- paste0("c", cells$g, "_", ifelse(cells$e < 0, "m", "p"), abs(cells$e))
  data <- data.frame(y = d$y, unit = d$unit, year = d$year, design)
  m <- feols(as.formula(paste("y ~", paste(colnames(design), collapse = "+"), "| unit + year")), data = data,
             cluster = ~unit, ssc = ssc(adj = FALSE, cluster.adj = FALSE), fixef.tol = 3e-12, fixef.iter = 1e6, notes = FALSE)
  names <- names(coef(m))
  list(cells = cells, names = colnames(design), coef = setNames(as.numeric(coef(m)), names),
       se = setNames(as.numeric(m$se), names))
}
out <- lapply(unseen, function(drop) {
  d <- panel[!drop(panel), ]
  a <- fit(d, FALSE); b <- fit(d, TRUE)
  same <- sapply(a$names, function(n) n %in% names(a$coef) && n %in% names(b$coef) && abs(a$coef[[n]] - b$coef[[n]]) < 1e-7)
  list(g = a$cells$g, t = a$cells$g + a$cells$e, identified = unname(same),
       estimate = unname(sapply(a$names, function(n) if (same[[n]]) a$coef[[n]] else NA)),
       se = unname(sapply(a$names, function(n) if (same[[n]]) a$se[[n]] else NA)))
})
write_json(c(out, list(fixest = as.character(packageVersion("fixest")))), file.path(here, "fixest.json"),
           digits = 17, auto_unbox = TRUE, na = "null")
