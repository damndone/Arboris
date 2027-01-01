options(digits=17)
for (n in c(64,120,253)) {
    f <- read.csv(sprintf("sample%d.csv",n))
    iv <- cbind(1,f$x,fitted(lm(d ~ x + z, f)))
    beta <- unname(qr.solve(iv,f$y))
    residual <- drop(f$y - cbind(1,f$x,f$d) %*% beta)
    scores <- iv * residual
    u <- rowSums(scores[,2:3])
    ms <- ceiling(4*(n/100)^(2/9))
    g <- sapply(1:ms, function(k) crossprod(tail(u,-k),head(u,-k)))
    lag <- min(n-1, ceiling(1.1447 * (n*(sum(2*(1:ms)*g)/(sum(u^2)+2*sum(g)))^2)^(1/3)))
    weight <- toeplitz(pmax(1-(0:(n-1))/(lag+1),0))
    score <- scores %*% solve(crossprod(iv))
    se <- sqrt(diag(crossprod(score,weight %*% score)))
    cat(n,lag,beta,se,2*pnorm(-abs(beta/se)),"\n")
}
