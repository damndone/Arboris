library(did)
library(HonestDiD)
guard <- get("honest_did.AGGTEobj", asNamespace("HonestDiD"))
event_study <- function(data, base) {
  m <- att_gt(yname="y", tname="year", idname="unit", gname="cohort", xformla=~1, data=data,
              bstrap=FALSE, cband=FALSE, allow_unbalanced_panel=TRUE, base_period=base,
              control_group="nevertreated", est_method="dr")
  aggte(m, type="dynamic", na.rm=TRUE)
}
rejection <- function(a, expected) {
  problem <- tryCatch({guard(a, e=0); ""}, error=function(e) conditionMessage(e))
  stopifnot(grepl(expected, problem, fixed=TRUE))
}
out <- file("r.txt", "w")
emit <- function(key, values) {
  writeLines(paste(c(key, sprintf("%.17g", values)), collapse=" "), out)
  flush(out)
}
for (name in c("complete", "post", "pre", "start", "multiple")) {
  d <- read.csv(paste0(name, ".csv"))
  g <- unique(d$cohort[d$cohort != 0])
  stopifnot(length(g) == 1)
  ref <- d[d$year == g-1, c("unit", "y")]
  names(ref)[2] <- "previous"
  observed <- merge(d, ref, by="unit")
  support <- c(-1)
  for (t in sort(setdiff(unique(d$year), g-1))) {
    pairs <- subset(observed, year == t & is.finite(y) & is.finite(previous))
    changes <- split(pairs$y-pairs$previous, pairs$cohort != 0)
    if (length(changes) != 2) next
    support <- c(support, t-g)
    att <- mean(changes[["TRUE"]]) - mean(changes[["FALSE"]])
    se <- sqrt(sum(vapply(changes, function(x) sum((x-mean(x))^2)/length(x)^2, numeric(1))))
    emit(paste(name, t-g, sep="_"), c(att, se))
  }
  emit(paste0(name, "_continuous"), as.integer(all(diff(sort(support)) == 1)))
  a <- event_study(d, "universal")
  stopifnot(identical(as.numeric(a$egt), as.numeric(sort(support))))
  if (name != "complete") rejection(a, "consecutive time periods")
}
d <- read.csv("complete.csv")
rejection(event_study(d, "varying"), "universal base period")
a <- event_study(d, "universal")
keep <- a$egt != -1
for (i in which(keep)) emit(paste0("package_", a$egt[i]), c(a$att.egt[i], a$se.egt[i]))
emit("package_average", c(a$overall.att, a$overall.se))
b <- a$att.egt[keep]
scores <- a$inf.function$dynamic.inf.func.e[,keep,drop=FALSE]
v <- crossprod(scores)/nrow(scores)^2
npre <- sum(a$egt < -1)
npost <- sum(a$egt >= 0)
grid <- seq(0, 2, by=0.5)
l <- rep(1/npost, npost)
rm <- createSensitivityResults_relativeMagnitudes(b, v, npre, npost, method="Conditional", Mbarvec=grid,
                                                  l_vec=l, alpha=0.05, gridPoints=1000, seed=0)
emit("rm", c(rm$lb, rm$ub))
qfold <- function(p, mu=0, sd=1, ...) {
  vapply(mu, function(m) {
    uniroot(function(x) pnorm((x-m)/sd)-pnorm((-x-m)/sd)-p, lower=0, upper=abs(m)+20*sd, tol=1e-12)$root
  }, numeric(1))
}
assignInNamespace(".qfoldednormal", qfold, ns="HonestDiD")
sd <- vapply(grid*max(sqrt(diag(v))), function(bound) {
  r <- findOptimalFLCI(betahat=b, sigma=v, numPrePeriods=npre, numPostPeriods=npost,
                       l_vec=l, M=bound, alpha=0.05, numPoints=100, seed=0)
  as.numeric(r$FLCI)
}, numeric(2))
emit("sd", c(sd[1,],sd[2,]))
writeLines("complete", out)
close(out)
