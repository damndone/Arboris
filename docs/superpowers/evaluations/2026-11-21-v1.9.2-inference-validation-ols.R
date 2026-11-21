# Rscript --vanilla <this file>. Parameter order is (intercept, x).
i <- 1:17
x <- (7*i) %% 13 - 6
y <- (3*i*i+2*i) %% 19 - 8
g <- rep(1:5, c(2,4,3,5,3))
fit <- lm(y ~ x)
emit <- function(method, value) {
    cat(method, sprintf("%.17g", as.vector(t(value))), "\n")
}
for (m in paste0("HC", 0:3)) emit(m, sandwich::vcovHC(fit, type=m))
for (m in c("CR1S", "CR2", "CR3")) {
    v <- clubSandwich::vcovCR(fit, cluster=g, type=m)
    emit(m, v)
    if (m == "CR2") emit("Satterthwaite", clubSandwich::coef_test(fit, vcov=v)$df_Satt)
}
emit("HAC2", sandwich::NeweyWest(fit, lag=2, prewhite=FALSE, adjust=FALSE))
