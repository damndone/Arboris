suppressPackageStartupMessages(library(quantreg))
options(digits=17)
q <- c(.25, .5, .51, .75)
for (name in c("binary","continuous")) {
    d <- read.csv(paste0(name, ".csv"))
    x <- model.matrix(y ~ ., d)
    model <- rq(y ~ ., data=d, tau=q, method="br")
    b <- coef(model)
    bread <- lapply(1:length(q), function(k) {
        u <- residuals(model)[, k]
        h <- .9 * min(sd(u), IQR(u)/(2*qnorm(.75))) * length(u)^(-.2)
        solve(crossprod(x, x * dnorm(u, sd=h)))
    })
    vcov_pair <- function(i, j) (min(q[i], q[j]) - q[i]*q[j]) * bread[[i]] %*% crossprod(x) %*% bread[[j]]
    for (i in 1:(length(q)-1)) {
        j <- i + 1
        cross <- diag(vcov_pair(i,j))
        change <- b[,j]-b[,i]
        se <- sqrt(diag(vcov_pair(i,i)+vcov_pair(j,j))-2*cross)
        for (k in seq_along(change))
            cat(name,i,k,b[k,i],b[k,j],cross[k],se[k],2*pnorm(-abs(change[k]/se[k])),"\n")
    }
}
