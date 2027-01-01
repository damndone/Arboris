options(digits=17)
emit <- function(...) cat(..., "\n")
normal <- function(z) log(2) + pnorm(-abs(z), log.p=TRUE)
for (gap in c(1e5, 1e8, 1e9, 1e12)) {
    y <- rep(c(-1,0,1),30)+rep(c(0,gap,-gap),each=30)
    g <- factor(rep(1:3,each=30))
    m <- tapply(y,g,mean)
    ss <- sum((y-m[g])^2)
    f <- sum((m[g]-mean(y))^2)/2/(ss/87)
    emit("spread",gap,ss,f,pf(f,2,87,lower.tail=FALSE,log.p=TRUE),summary(aov(y~g))[[1]][1,4])
}
groups <- list(c(1,3,1,2,4), c(3,3,4,2,4), c(2,1,2,3,5))
g <- factor(rep(1:3,each=5))
y <- unlist(groups)
a <- summary(aov(y~g))[[1]]
emit("effect",a[1,2]/sum(a[,2]),(a[1,2]-a[1,1]*a[2,3])/(sum(a[,2])+a[2,3]))
for (power in c(-900,-300,0,300,900)) {
    unit <- 2^power
    x <- c(1,3,2,1,2)*unit
    y <- x+2*unit
    z <- x+unit
    v <- max(abs(c(x,y,z)))
    one <- t.test(x/v)
    two <- t.test(x/v,y/v)
    model <- summary(aov(c(x,y,z)/v~g))[[1]]
    sd.p <- sqrt((var(x/v)+var(y/v))/2)
    emit("unit",power,one$statistic,one$p.value,two$statistic,two$p.value,model[1,4],model[1,5],
        (mean(x/v)-mean(y/v))/sd.p,sd.p*(v/unit),one$conf.int*(v/unit))
}
for (n in c(1900,3000)) {
    x <- seq_len(n)
    w <- wilcox.test(x,exact=FALSE,correct=FALSE)
    z <- (w$statistic-sum(x)/2)/sqrt(sum(x^2)/4)
    emit("signed",n,z,normal(z))
}
for (n in c(960,1300)) {
    x <- seq_len(n)
    y <- n+x
    u <- wilcox.test(x,y,exact=FALSE,correct=TRUE)
    z <- (abs(u$statistic-n*n/2)-.5)/sqrt(n*n*(2*n+1)/12)
    h <- kruskal.test(list(x,y))$statistic
    emit("groups",n,z,normal(z),h,pchisq(h,1,lower.tail=FALSE,log.p=TRUE))
}
for (n in c(172,200)) for (flips in 0:1) {
    x <- y <- seq_len(n)
    if (flips==1) y[1:2] <- 2:1
    inversions <- round((1-cor(x,y,method="kendall"))*choose(n,2)/2)
    stopifnot(inversions==flips)
    emit("order",n,flips,log(2)+log(1+(n-1)*flips)-lfactorial(n))
}
for (n in c(1700,2100)) {
    x <- rep(seq_len(n),each=2)
    z <- cor.test(x,-x,method="kendall",exact=FALSE,continuity=FALSE)$statistic
    emit("ties",n,z,normal(z))
}
for (n in c(720,1000)) {
    x <- chisq.test(matrix(c(n,1,1,n),2),correct=TRUE)$statistic
    emit("chi",n,x,pchisq(x,1,lower.tail=FALSE,log.p=TRUE))
}
for (n in c(522,702)) for (extra in 0:1) {
    a <- n+1
    b <- a+extra
    weight <- lchoose(a,0:a)+lchoose(b,a:0)-lchoose(a+b,a)
    logp <- weight[weight<=weight[n+1]]
    emit("exact",n,extra,max(logp)+log(sum(exp(logp-max(logp)))),fisher.test(matrix(c(n,1,1,n+extra),2))$p.value)
}
for (n in c(600,1200)) {
    x <- rep(c(-1,1,-.5,.5),n/4)
    y <- c(x,x*10)
    g <- factor(rep(1:2,each=n))
    dev <- abs(y-ave(y,g,FUN=median))
    f <- summary(aov(dev~g))[[1]][1,4]
    b <- bartlett.test(y,g)$statistic
    emit("variance",n,f,log(2)+pt(-sqrt(f),2*n-2,log.p=TRUE),b,pchisq(b,1,lower.tail=FALSE,log.p=TRUE))
}

data <- c(1.25,3.5,2,4.25,5,2.75,6.5,3.25,7,4.5,8.25,5.75)
check <- function(id,x,g) {
    a <- summary(aov(x ~ factor(g)))[[1]]
    emit("reference",id,a[1,4],a[1,5])
}
check(1,rev(data)[1:11],(0:10)%%3)
check(2,data,(0:11)%%4)
check(3,c(1,3,2,5,4,8),rep(1:3,each=2))
check(4,c(6,7,3,2,9,1,6,8,9,7,6,4),rep(1:3,each=4))
