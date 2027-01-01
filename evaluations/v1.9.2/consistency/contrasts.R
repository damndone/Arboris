options(digits=17)
for (q in c(1,2,3,7,64,300)) {
    for (x in c(1444,1600,10000)) cat("chi2", q, x, pchisq(x,q,lower.tail=FALSE,log.p=TRUE),"\n")
    for (d in c(100, 500, 8000)) {
        x <- 1e6
        cat("F", q, d, x, pf(x,q,d,lower.tail=FALSE,log.p=TRUE),"\n")
    }
}
