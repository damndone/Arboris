#!/usr/bin/env Rscript
args <- commandArgs(trailingOnly = TRUE)
cases_dir <- args[1]
out_path <- if (length(args) > 1) args[2] else "tests/fixtures/discrete_causal_graph/oracle.json"
suppressMessages({ library(pcalg); library(bnlearn); library(jsonlite) })
manifest <- fromJSON(file.path(cases_dir, "manifest.json"))

as_factors <- function(d) as.data.frame(lapply(d, function(v) factor(v, levels = sort(unique(v)))))

g2_independence_test <- function(f) {
  nl <- sapply(f, nlevels); n <- nrow(f); nm <- names(f)
  function(x, y, S, suffStat) {
    df <- (nl[x] - 1) * (nl[y] - 1) * prod(nl[S])
    if (n < 10 * df) return(1)
    ci.test(nm[x], nm[y], if (length(S)) nm[S] else NULL, data = f, test = "mi")$p.value
  }
}

graphs <- list()
for (name in names(manifest$sha256)) {
  f <- as_factors(read.csv(file.path(cases_dir, paste0(name, ".csv"))))
  by_alpha <- list()
  for (alpha in manifest$alphas) {
    fit <- pc(suffStat = list(), indepTest = g2_independence_test(f), alpha = alpha, labels = names(f),
              skel.method = "stable", u2pd = "relaxed", conservative = TRUE, solve.confl = TRUE)
    skeleton <- amat(pc.stable(f, test = "mi", alpha = alpha))
    by_alpha[[format(alpha)]] <- list(pcalg_pdag = unname(as(fit@graph, "matrix")),
                                      bnlearn_skeleton = unname(((skeleton + t(skeleton)) > 0) * 1L))
  }
  graphs[[name]] <- list(sha256 = manifest$sha256[[name]], by_alpha = by_alpha)
}

tests <- read.csv(file.path(cases_dir, "g2_tests.csv"), stringsAsFactors = FALSE, colClasses = c(given = "character"))
g2 <- lapply(seq_len(nrow(tests)), function(i) {
  f <- as_factors(read.csv(file.path(cases_dir, paste0(tests$case[i], ".csv"))))
  given <- if (is.na(tests$given[i]) || tests$given[i] == "") integer(0) else as.integer(strsplit(tests$given[i], " ")[[1]]) + 1L
  r <- ci.test(names(f)[tests$x[i] + 1], names(f)[tests$y[i] + 1], if (length(given)) names(f)[given] else NULL,
               data = f, test = "mi")
  list(case = tests$case[i], x = tests$x[i], y = tests$y[i], given = I(given - 1L),
       g_square = sprintf("%.17g", unname(r$statistic)), df = unname(r$parameter))
})

meta <- list(pcalg = as.character(packageVersion("pcalg")), bnlearn = as.character(packageVersion("bnlearn")),
             r = R.version.string,
             pc = "pc(skel.method = 'stable', u2pd = 'relaxed', conservative = TRUE, solve.confl = TRUE)",
             independence = "bnlearn ci.test(test = 'mi'); p = 1 when rows < 10 df (pcalg disCItest adaptDF = FALSE)",
             skeleton = "bnlearn pc.stable(test = 'mi'), which has no rows-per-df rule")
writeLines(toJSON(list(meta = meta, graphs = graphs, g_square = g2), auto_unbox = TRUE, digits = NA), out_path)
