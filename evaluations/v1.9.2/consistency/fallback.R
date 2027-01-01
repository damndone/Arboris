options(digits=17)
for(n in c(40, 64, 107)) {
    x <- seq_len(n)
    y <- as.integer(x > floor(n/2))
    model <- lm(y ~ x)
    for (type in c("HC1","HC3","classical")) {
        covariance <- if(type == "classical") vcov(model) else sandwich::vcovHC(model, type=type)
        se <- sqrt(covariance["x","x"])
        estimate <- coef(model)[["x"]]
        cat(n,type,estimate,se,2*pt(-abs(estimate/se), model$df.residual),covariance[1,2],covariance[1,1],"\n")
    }
}
