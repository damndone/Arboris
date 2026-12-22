#!/usr/bin/env Rscript
#' Recompute every QR55 task in R, under each standard reading of its question (see CRITERIA.md).
#' Written from the questions alone, independently of recompute.py. Usage:
#'   Rscript recompute.R <QRData benchmark/data directory> <output json>
suppressMessages({ library(jsonlite); library(pcalg); library(bnlearn) })
args <- commandArgs(trailingOnly = TRUE)
data_dir <- args[1]
out_path <- args[2]
rd <- function(name) read.csv(file.path(data_dir, name), check.names = FALSE, stringsAsFactors = FALSE)
r2 <- function(x, d) round(x + 0, d)
res <- list()

paired <- function(a, b) {
  d <- (a - b)[!is.na(a - b)]
  tt <- t.test(d)
  list(se = sd(d) / sqrt(length(d)), t = unname(tt$statistic), p = tt$p.value, lower = tt$conf.int[1],
       upper = tt$conf.int[2], p_greater = t.test(d, alternative = "greater")$p.value)
}

smoking <- rd("smoking.csv")
res[["qrdata.006"]] <- list(rows = nrow(smoking))
kind <- function(v) if (is.numeric(v)) "numerical" else "categorical"
res[["qrdata.007"]] <- list(dtype = kind(smoking$smoke))
res[["qrdata.008"]] <- list(dtype = kind(smoking$highest_qualification))
res[["qrdata.009"]] <- list(dtype = kind(smoking$amt_weekends))
aqi <- na.omit(rd("pm25_2011_durham.csv")$daily_aqi_value)
m3 <- mean((aqi - mean(aqi))^3) / mean((aqi - mean(aqi))^2)^1.5
res[["qrdata.014"]] <- list(sample_skewness = if (m3 > 0) "right skewed" else "left skewed",
                            mean_vs_median = if (mean(aqi) > median(aqi)) "right skewed" else "left skewed")
heart <- rd("heart_transplant.csv")
tab <- table(heart$transplant, heart$survived)
yn <- function(p) if (p < 0.05) "no" else "yes"
res[["qrdata.027"]] <- list(chi2_yates = yn(chisq.test(tab, correct = TRUE)$p.value),
                            chi2_plain = yn(chisq.test(tab, correct = FALSE)$p.value),
                            fisher = yn(fisher.test(tab)$p.value))
dead <- tapply(heart$survived == "dead", heart$transplant, mean)
res[["qrdata.028"]] <- list(difference = r2(dead[["control"]] - dead[["treatment"]], 2))
loans <- rd("loans_full_schema.csv")
res[["qrdata.031"]] <- list(one_value_per_loan = if (all(!is.na(loans$homeownership) & loans$homeownership != "")) "yes" else "no")
res[["qrdata.032"]] <- list(share = r2(mean(loans$homeownership %in% c("MORTGAGE", "OWN")), 2))
res[["qrdata.033"]] <- list(share = r2(mean(loans$application_type == "joint" & loans$homeownership == "MORTGAGE"), 3))
fcid <- rd("fcid.csv")
p_in <- sum(fcid$num_of_adults[fcid$height > 180 & fcid$height < 185]) / sum(fcid$num_of_adults)
res[["qrdata.054"]] <- list(bins_inside_180_185 = r2((1 - p_in)^3, 2))
relax <- na.omit(rd("gss2010.csv")$hrsrelax)
res[["qrdata.068"]] <- list(margin_scales_with_root_n = if (2500 > length(relax)) "smaller" else "larger")
fish <- rd("fish_oil_18.csv")
x <- fish[["myocardioal_infarction.myocardioal_infarction"]]
n <- x + fish[["myocardioal_infarction.no_event"]]
pt <- prop.test(x, n, correct = FALSE)
arm <- factor(c("fish_oil", "placebo"), levels = c("placebo", "fish_oil"))
ratio_length <- function(link) {
  fit <- glm(cbind(x, n - x) ~ arm, family = binomial(link = link))
  diff(exp(confint.default(fit)["armfish_oil", ]))
}
res[["qrdata.070"]] <- list(wald_difference_length = r2(diff(pt$conf.int), 3), raw = diff(pt$conf.int),
                            risk_ratio_log_wald_length = r2(ratio_length("log"), 3),
                            odds_ratio_log_wald_length = r2(ratio_length("logit"), 3))
res[["qrdata.079"]] <- list(success_failure_10 = if (all(tab >= 10)) "yes" else "no")
books <- rd("ucla_textbooks_f18.csv")
nw <- paired(books$bookstore_new, books$amazon_new)
us <- paired(books$bookstore_used, books$amazon_used)
res[["qrdata.103"]] <- list(new_paired = r2(nw$se, 2), used_paired = r2(us$se, 2))
res[["qrdata.104"]] <- list(new_paired = r2(nw$t, 2), used_paired = r2(us$t, 2))
res[["qrdata.106"]] <- list(new_paired = r2(nw$lower, 2), used_paired = r2(us$lower, 2), new_raw = nw$lower)
climate <- rd("climate70.csv")
hot <- paired(climate$dx90_2018, climate$dx90_1948)
res[["qrdata.108"]] <- list(paired_two_sided = r2(hot$p, 3))
res[["qrdata.109"]] <- list(paired_one_sided = if (hot$p_greater < 0.05) "Type 1 Error" else "Type 2 Error")
res[["qrdata.110"]] <- list(paired_interval = if (hot$lower <= 0 && hot$upper >= 0) "yes" else "no")

option_of <- function(m, labels, a, b, opts) {
  i <- match(a, labels); j <- match(b, labels)
  fwd <- m[i, j] == 1 && m[j, i] == 0
  bwd <- m[j, i] == 1 && m[i, j] == 0
  none <- m[i, j] == 0 && m[j, i] == 0
  if (fwd) return(opts[["first"]])
  if (bwd) return(opts[["second"]])
  if (none) return(if (is.null(opts[["none"]])) "no option" else opts[["none"]])
  "no option"
}

reach <- function(m, from, to, definite) {
  step <- if (definite) (m == 1 & t(m) == 0) else (m == 1)
  seen <- from; frontier <- from
  while (length(frontier)) {
    nxt <- integer(0)
    for (u in frontier) for (v in which(step[u, ])) {
      if (v == to) return(TRUE)
      if (!(v %in% seen)) { seen <- c(seen, v); nxt <- c(nxt, v) }
    }
    frontier <- nxt
  }
  FALSE
}

path_option_of <- function(m, labels, a, b, opts) {
  i <- match(a, labels); j <- match(b, labels)
  fwd <- reach(m, i, j, TRUE); bwd <- reach(m, j, i, TRUE)
  if (fwd && !bwd) return(opts[["first"]])
  if (bwd && !fwd) return(opts[["second"]])
  if (!reach(m, i, j, FALSE) && !reach(m, j, i, FALSE))
    return(if (is.null(opts[["none"]])) "no option" else opts[["none"]])
  "no option"
}

continuous <- list(
  "qrdata.222" = list("arctic.csv", "Residual_cloud_water", "Residual_SLP", list(first = "A", second = "B", none = "D")),
  "qrdata.224" = list("arctic.csv", "Residual_heat_flux", "Residual_longwave", list(first = "A", second = "B", none = "D")),
  "qrdata.226" = list("arctic.csv", "Residual_RH", "Residual_GH_mean", list(first = "A", second = "B", none = "D")),
  "qrdata.239" = list("arctic.csv", "Residual_cloud_water", "Residual_u10m", list(first = "A", second = "B", none = "D")),
  "qrdata.275" = list("flow.csv", "PKC", "p44/42", list(first = "A", second = "B", none = "C")),
  "qrdata.281" = list("flow.csv", "PIP2", "plcg", list(first = "A", second = "B", none = "C")),
  "qrdata.283" = list("flow.csv", "pjnk", "P38", list(first = "A", second = "B", none = "C")),
  "qrdata.309" = list("flow.csv", "pmek", "praf", list(first = "A", second = "B", none = "C")))
graphs <- list()
for (task in names(continuous)) {
  spec <- continuous[[task]]
  if (is.null(graphs[[spec[[1]]]])) {
    d <- rd(spec[[1]])
    fit <- pc(suffStat = list(C = cor(d), n = nrow(d)), indepTest = gaussCItest, alpha = 0.05, labels = names(d),
              skel.method = "stable", u2pd = "relaxed", conservative = TRUE, solve.confl = TRUE)
    graphs[[spec[[1]]]] <- list(m = as(fit@graph, "matrix"), labels = names(d))
  }
  g <- graphs[[spec[[1]]]]
  res[[task]] <- list(pcalg_gauss = option_of(g$m, g$labels, spec[[2]], spec[[3]], spec[[4]]),
                     pcalg_gauss_path = path_option_of(g$m, g$labels, spec[[2]], spec[[3]], spec[[4]]))
}

g2_test <- function(f) {
  nl <- sapply(f, nlevels); nr <- nrow(f); nm <- names(f)
  function(x, y, S, suffStat) {
    if (nr < 10 * (nl[x] - 1) * (nl[y] - 1) * prod(nl[S])) return(1)
    ci.test(nm[x], nm[y], if (length(S)) nm[S] else NULL, data = f, test = "mi")$p.value
  }
}
discrete <- list(
  "qrdata.116" = list("Neuropathic_4.csv", "R tibia pain", "R T2 radiculopathy", list(first = "A", second = "B", none = "C")),
  "qrdata.122" = list("Neuropathic_10.csv", "R thumb trouble", "L Central chest pain", list(first = "A", second = "B", none = "C")),
  "qrdata.171" = list("Neuropathic_pairwise_9.csv", "R heel pain", "L S1 radiculopathy", list(first = "A", second = "B")),
  "qrdata.193" = list("Neuropathic_pairwise_31.csv", "R L5 radiculopathy", "L front knee pain", list(first = "A", second = "B")))
for (task in names(discrete)) {
  spec <- discrete[[task]]
  d <- rd(spec[[1]])
  d <- d[, sapply(d, function(v) length(unique(v)) > 1), drop = FALSE]
  if (!(spec[[2]] %in% names(d)) || !(spec[[3]] %in% names(d))) {
    absent <- "a pair column is absent or constant"
    res[[task]] <- list(pcalg_g2 = absent, bnlearn_pc_stable = absent, pcalg_g2_path = absent, bnlearn_pc_stable_path = absent)
    next
  }
  f <- as.data.frame(lapply(d, function(v) factor(v, levels = sort(unique(v)))), check.names = FALSE)
  fit <- pc(suffStat = list(), indepTest = g2_test(f), alpha = 0.05, labels = names(f), skel.method = "stable",
            u2pd = "relaxed", conservative = TRUE, solve.confl = TRUE)
  learned <- pc.stable(f, test = "mi", alpha = 0.05)
  bn <- amat(cextend(learned, strict = FALSE))
  pdag <- amat(learned)
  g2 <- as(fit@graph, "matrix")
  res[[task]] <- list(pcalg_g2 = option_of(g2, names(f), spec[[2]], spec[[3]], spec[[4]]),
                      bnlearn_pc_stable = option_of(bn, names(f), spec[[2]], spec[[3]], spec[[4]]),
                      pcalg_g2_path = path_option_of(g2, names(f), spec[[2]], spec[[3]], spec[[4]]),
                      bnlearn_pc_stable_path = path_option_of(pdag, names(f), spec[[2]], spec[[3]], spec[[4]]))
}
res[["qrdata.248"]] <- list(malformed = "options A and B name the same variable twice")

estimate <- function(d, tr, out, cov, which) {
  t <- d[[tr]]; y <- d[[out]]; X <- as.matrix(d[, cov])
  ols <- unname(coef(lm(y ~ t + X))[2])
  f1 <- lm(y ~ X, subset = t == 1); f0 <- lm(y ~ X, subset = t == 0)
  m1 <- cbind(1, X) %*% coef(f1); m0 <- cbind(1, X) %*% coef(f0)
  e <- fitted(glm(t ~ X, family = binomial()))
  e <- pmin(pmax(e, 1e-6), 1 - 1e-6)
  if (which == "ate") {
    ipw <- sum(t * y / e) / sum(t / e) - sum((1 - t) * y / (1 - e)) / sum((1 - t) / (1 - e))
    aipw <- mean(m1 - m0 + t * (y - m1) / e - (1 - t) * (y - m0) / (1 - e)); ri <- mean(m1 - m0)
  } else if (which == "att") {
    w <- e / (1 - e)
    ipw <- mean(y[t == 1]) - sum((1 - t) * w * y) / sum((1 - t) * w)
    aipw <- sum(t * (y - m0) - (1 - t) * w * (y - m0)) / sum(t); ri <- mean((m1 - m0)[t == 1])
  } else {
    w <- (1 - e) / e
    ipw <- sum(t * w * y) / sum(t * w) - mean(y[t == 0])
    aipw <- sum((1 - t) * (m1 - y) + t * w * (y - m1)) / sum(1 - t); ri <- mean((m1 - m0)[t == 0])
  }
  list(ols_adjusted = ols, regression_imputation = ri, ipw = ipw, aipw = aipw)
}
for (spec in list(list("qrdata.312", "ihdp_0.csv", "ate"), list("qrdata.316", "ihdp_1.csv", "att"),
                  list("qrdata.319", "ihdp_2.csv", "att"), list("qrdata.322", "ihdp_3.csv", "att"),
                  list("qrdata.323", "ihdp_3.csv", "atc"), list("qrdata.327", "ihdp_5.csv", "ate"))) {
  d <- rd(spec[[2]])
  res[[spec[[1]]]] <- lapply(estimate(d, "treatment", "y", grep("^x", names(d), value = TRUE), spec[[3]]), r2, 2)
}
for (spec in list(list("qrdata.343", "jobs_1.csv"), list("qrdata.349", "jobs_7.csv"), list("qrdata.351", "jobs_9.csv"))) {
  d <- rd(spec[[2]])
  res[[spec[[1]]]] <- lapply(estimate(d, "t", "y", grep("^x", names(d), value = TRUE), "att"), r2, 3)
}

online <- subset(rd("online_classroom.csv"), format_blended == 0)
res[["qrdata.352"]] <- list(ols = r2(coef(lm(falsexam ~ format_ol, online))[["format_ol"]], 2))
wage <- rd("wage.csv"); wage$hwage <- wage$wage / wage$hours
rest <- setdiff(names(wage), c("wage", "hours", "hwage"))
b_hourly <- coef(lm(reformulate(rest, "log(hwage)"), wage))[["educ"]]
b_total <- coef(lm(reformulate(c("hours", rest), "log(wage)"), wage))[["educ"]]
res[["qrdata.354"]] <- list(log_hourly_100b = sprintf("%.2f%%", 100 * b_hourly),
                            log_hourly_exp = sprintf("%.2f%%", 100 * (exp(b_hourly) - 1)),
                            log_wage_with_hours_100b = sprintf("%.2f%%", 100 * b_total))
lv <- coef(lm(hwage ~ educ, wage)); lg <- coef(lm(log(hwage) ~ educ, wage))
res[["qrdata.355"]] <- list(predicted_hourly_at_12 = r2(lv[[1]] + 12 * lv[[2]], 2), twelve_years_slope = r2(12 * lv[[2]], 2),
                            one_year_slope = r2(lv[[2]], 2), log_predicted_at_12 = r2(exp(lg[[1]] + 12 * lg[[2]]), 2))
em <- rd("collections_email.csv")
res[["qrdata.356"]] <- list(
  credit_limit_and_risk_score = r2(coef(lm(payments ~ email + credit_limit + risk_score, em))[["email"]], 2),
  credit_limit = r2(coef(lm(payments ~ email + credit_limit, em))[["email"]], 2),
  risk_score = r2(coef(lm(payments ~ email + risk_score, em))[["email"]], 2),
  unadjusted = r2(coef(lm(payments ~ email, em))[["email"]], 2))
res[["qrdata.360"]] <- list(agreement_is_post_treatment = if (all(em$agreement[em$email == 0] == 0)) "no" else "yes")
push <- rd("app_engagement_push.csv")
ols_push <- coef(lm(in_app_purchase ~ 1 + push_assigned + push_delivered, push))[["push_delivered"]]
iv <- cov(push$in_app_purchase, push$push_assigned) / cov(push$push_delivered, push$push_assigned)
res[["qrdata.364"]] <- list(iv_wald_vs_regression = if (iv < ols_push) "B" else if (iv > ols_push) "A" else "C",
                            regression = ols_push, iv = iv)
bb <- rd("billboard_impact.csv")
cm <- tapply(bb$deposits, list(bb$poa, bb$jul), mean)
res[["qrdata.368"]] <- list(two_by_two = r2((cm["1", "1"] - cm["1", "0"]) - (cm["0", "1"] - cm["0", "0"]), 2),
                            interaction_ols = r2(coef(lm(deposits ~ poa * jul, bb))[["poa:jul"]], 2))
cig <- rd("smoking2.csv")
cig$california <- as.logical(cig$california); cig$after_treatment <- as.logical(cig$after_treatment)
ca <- unique(cig$state[cig$california])
wide <- reshape(cig[, c("state", "year", "cigsale")], idvar = "year", timevar = "state", direction = "wide")
wide <- wide[order(wide$year), ]
pre_years <- sort(unique(cig$year[!cig$after_treatment])); post_years <- sort(unique(cig$year[cig$after_treatment]))
donor_cols <- setdiff(grep("^cigsale\\.", names(wide), value = TRUE), paste0("cigsale.", ca))
Yt <- wide[wide$year %in% pre_years, paste0("cigsale.", ca)]
Yd <- as.matrix(wide[wide$year %in% pre_years, donor_cols])
project_simplex <- function(v) {
  u <- sort(v, decreasing = TRUE); css <- cumsum(u)
  k <- max(which(u - (css - 1) / seq_along(u) > 0))
  pmax(v - (css[k] - 1) / k, 0)
}
gram <- crossprod(Yd); target_cross <- crossprod(Yd, Yt)
step <- 1 / (2 * max(eigen(gram, symmetric = TRUE, only.values = TRUE)$values))
w <- rep(1 / length(donor_cols), length(donor_cols)); z <- w; momentum <- 1
for (iteration in 1:200000) {
  previous <- w
  w <- project_simplex(z - step * 2 * (gram %*% z - target_cross))
  next_momentum <- (1 + sqrt(1 + 4 * momentum^2)) / 2
  z <- w + ((momentum - 1) / next_momentum) * (w - previous)
  momentum <- next_momentum
  if (max(abs(w - previous)) < 1e-13) break
}
best <- list(value = sum((Yt - Yd %*% w)^2), iterations = iteration)
gap <- wide[wide$year %in% post_years, paste0("cigsale.", ca)] - as.matrix(wide[wide$year %in% post_years, donor_cols]) %*% w
res[["qrdata.374"]] <- list(convex_weights_pre_cigsale = r2(mean(gap), 2))
mw <- rd("minwage.csv")
share <- function(d, period) {
  fl <- d[[paste0("full", period)]]; pt <- d[[paste0("part", period)]]
  c(per_restaurant = mean(fl / (fl + pt), na.rm = TRUE), pooled = sum(fl, na.rm = TRUE) / sum((fl + pt)[!is.na(fl + pt)]))
}
groups <- list("qrdata.380" = list(mw[mw$location != "PA", ], mw[mw$location == "PA", ]),
               "qrdata.381" = list(mw[mw$chain == "burgerking" & mw$location %in% c("northNJ", "southNJ"), ],
                                   mw[mw$chain == "burgerking" & mw$location == "PA", ]))
for (task in names(groups)) {
  row <- list()
  for (period in c("After", "Before")) {
    dd <- share(groups[[task]][[1]], period) - share(groups[[task]][[2]], period)
    row[[paste0(tolower(period), "_per_restaurant")]] <- r2(dd[["per_restaurant"]], 3)
    row[[paste0(tolower(period), "_pooled")]] <- r2(dd[["pooled"]], 3)
  }
  res[[task]] <- row
}
face <- rd("face.csv")
gap_share <- (face$d.votes - face$r.votes) / (face$d.votes + face$r.votes)
res[["qrdata.390"]] <- list(two_party_share_gap = r2(cor(face$d.comp, gap_share), 3))
fl <- rd("florida.csv")
kept <- fl[fl$county != "PalmBeach", ]
res[["qrdata.397"]] <- list(r_squared = r2(summary(lm(Buchanan00 ~ Perot96, kept))$r.squared, 3), rows_dropped = nrow(fl) - nrow(kept))
fam <- rd("florentine.csv")
adj <- as.matrix(fam[, -1]); n_nodes <- nrow(adj)
start <- match("GUADAGNI", fam$FAMILY)
dist <- rep(Inf, n_nodes); dist[start] <- 0; frontier <- start
while (length(frontier)) {
  nxt <- integer(0)
  for (u in frontier) for (v in which(adj[u, ] == 1)) if (is.infinite(dist[v])) { dist[v] <- dist[u] + 1; nxt <- c(nxt, v) }
  frontier <- nxt
}
reach <- sum(dist[is.finite(dist)]); unreach <- sum(is.infinite(dist))
res[["qrdata.403"]] <- list(reachable_only = r2(1 / reach, 3), unreachable_at_n = r2(1 / (reach + unreach * n_nodes), 3),
                            literal_all_nodes = if (unreach > 0) 0 else r2(1 / reach, 3))
meta <- list(r = R.version.string, pcalg = as.character(packageVersion("pcalg")), bnlearn = as.character(packageVersion("bnlearn")),
             synthetic_control_loss = best$value, synthetic_control_iterations = best$iterations)
writeLines(toJSON(list(meta = meta, results = res[order(names(res))]), auto_unbox = TRUE, digits = NA, pretty = TRUE), out_path)
