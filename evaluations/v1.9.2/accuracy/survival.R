library(survival)
options(digits=17)
i <- 0:47
duration <- i %% 8 + 2
event <- as.integer((i %/% 8 + i %% 8) %% 4 != 0)
x <- (i %% 5 - 2) / 3 + (i >= 24)
group <- (i %% 5 < 2)
for (delta in c(0, -.2, .2, -10)) {
  entry <- ifelse(i < 24 | delta == -10, 0, duration - 1 + delta)
  packet <- survfit(Surv(entry, duration, event) ~ 1)
  for (rule in c("efron", "breslow")) {
    fit <- coxph(Surv(entry,duration,event) ~ x, ties=rule, control=coxph.control(eps=1e-14, toler.chol=1e-16))
    co <- summary(fit)$coefficients[1,]
    residual <- residuals(fit,type="schoenfeld")
    cat(delta,rule,co[c(1,2,3,5)],packet$n.risk[1],tapply(residual, names(residual), sum),"\n")
  }
}
