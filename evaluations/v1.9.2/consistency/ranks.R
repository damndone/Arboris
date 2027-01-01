options(digits=17)
emit <- function(...) cat(...,"\n")
for (n in c(12,720,1000)) for (layout in 0:2) {
    x <- 0:(n-1)
    data <- sapply(0:2,function(j) switch(layout+1,x+j,3*x+(x+j)%%3,floor((x+j)/2)))
    test <- friedman.test(data)
    emit("block",n,layout,test$statistic,test$parameter,pchisq(test$statistic,2,lower.tail=FALSE,log.p=TRUE))
}
for (n in c(1900,3000)) {
    x <- seq_len(n)
    ws <- wilcox.test(x, alternative="greater", exact=FALSE, correct=TRUE)
    z <- (ws$statistic-n*(n+1)/4-.5)/sqrt(n*(n+1)*(2*n+1)/24)
    emit("signed",n,z,pnorm(-z,log.p=TRUE))
    mw <- wilcox.test(x,x-n,alternative="greater",exact=FALSE,correct=TRUE)
    z <- (mw$statistic-n*n/2-.5)/sqrt(n*n*(2*n+1)/12)
    emit("group",n,z,pnorm(-z,log.p=TRUE))
}
for (rule in 0:2) {
    x <- 0:2999
    w <- if(rule==0) rank(x[-1]) else rank(x)
    pos <- if(rule==0) w else w[-1]
    denom <- if(rule==2) w else pos
    z <- (sum(pos)-1)/sqrt(sum(denom^2))
    emit("zeros",rule,z,log(2)+pnorm(-z,log.p=TRUE))
}
emit("allocation",520,-lchoose(1040,520))
emit("allocation",1030,-1030*log(2))
x <- rep(0:1699,each=2)
y <- -floor(x/2)
fit <- cor.test(x,y,method="kendall",exact=FALSE,continuity=FALSE)
emit("tie",fit$estimate,fit$statistic,log(2)+pnorm(-abs(fit$statistic),log.p=TRUE))
x <- rep(1:4,9)+rep(0:2,each=12)
g <- factor(rep(0:2,each=12))
a <- summary(aov(x~g))[[1]]
emit("residual",a[2,2],a[1,4],a[1,5])
if (file.exists("rho-r.txt")) {
    rho <- scan("rho-r.txt",what=double(),quiet=TRUE)
    d <- 1e6-2
    for (v in rho) emit("large",v,log(2)+pt(-abs(v)*sqrt(d/((1-v)*(1+v))),d,log.p=TRUE))
}

flat <- rep(1,8)
p <- suppressWarnings(wilcox.test(flat,flat,correct=TRUE,exact=FALSE)$p.value)
stopifnot(is.na(p))
u <- combn(16,8,function(i) sum(rank(c(flat,flat))[i])-36)
emit("point",unique(u),mean(u>=mean(u)))
