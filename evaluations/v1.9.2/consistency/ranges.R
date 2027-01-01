options(digits = 17)
for (n in c(3, 12, 30, 120, 6, 9)) {
    gap <- switch(as.character(n), "3"=.83456789, "12"=2, "30"=10, "120"=500, "6"=1e-6, "9"=0)
    y <- rep(c(-1,0,1), n) + rep(c(0,gap,1/3), each=n)
    g <- factor(rep(1:3, each=n))
    fit <- aov(y ~ g)
    tab <- TukeyHSD(fit)$g
    df <- df.residual(fit)
    means <- tapply(y,g,mean)
    delta <- combn(means,2,diff)
    se <- sqrt(sum((y-means[g])^2)/df/n)
    for (i in seq_len(nrow(tab))) {
        q <- abs(delta[i])/se
        peak <- -.5*df*log1p(q^2/(2*df))
        angle <- function(theta) exp(-.5*df*log1p(q^2/(2*df*cos(theta)^2))-peak)
        lp <- peak + log(6/pi * integrate(angle,0,pi/6,rel.tol=2e-13)$value)
        cat(n,i,df,q,delta[i],tab[i,2],tab[i,3],tab[i,4],lp,tab[i,1],deviance(fit),"\n")
    }
}
for (k in c(2,4,5,9,20)) {
    sizes <- 6+3*(seq_len(k)%%4)
    g <- factor(rep(seq_len(k), sizes))
    y <- rep(c(-1,0,1), length.out=length(g)) + as.numeric(g)/k
    fit <- aov(y ~ g)
    df <- df.residual(fit)
    t <- TukeyHSD(fit)$g[paste0(k,"-1"),]
    q <- t[[1]]/sqrt(.5*deviance(fit)/df*(1/sizes[k]+1/sizes[1]))
    cat(0,k,df,q,t[[1]],t[[2]],t[[3]],t[[4]],log(t[[4]]),"\n")
}
g <- factor(rep(1:3, each=12))
y <- as.numeric(g)
stopifnot(sum((y-ave(y,g))^2) == 0, sum((y-mean(y))^2) > 0)

conditional <- function(q, k, df) {
    given <- function(r) {
        integral <- function(z) k*dnorm(z)*(pnorm(z+q*r/sqrt(df))-pnorm(z))^(k-1)
        integrate(integral,-11,11,subdivisions=600,rel.tol=5e-13)$value
    }
    mass <- function(r) vapply(r,given,0.) * dchisq(r^2,df)*2*r
    1 - integrate(mass,max(0,sqrt(df)-12),sqrt(df)+12,rel.tol=5e-13)$value
}
for (k in c(2,4,5,9,20)) {
    sizes <- 6+3*(seq_len(k)%%4)
    df <- sum(sizes)-k
    q <- (1-1/k)/sqrt(.5*(2/3)*sum(sizes)/df*(1/sizes[k]+1/sizes[1]))
    critical <- qtukey(.95,k,df)
    cat(-1,k,df,q,conditional(q,k,df),critical,conditional(critical,k,df),"\n")
}
for (d in c(100000,1000000,10000000)) for (q in c(1,2,3,9)) for (z in c(38,40,100)) {
    lp <- pf(z^2/q,q,d,lower.tail=FALSE,log.p=TRUE)
    if (q == 1) stopifnot(abs(lp-log(2)-pt(-z,d,log.p=TRUE)) < 1e-10)
    b <- q/2
    a <- d/2
    s <- z*z
    relative <- function(h) exp((b-1)*log1p(h/s)-(a+b)*log1p(h/(d+s)))
    area <- integrate(relative,0,Inf,rel.tol=5e-14)$value
    direct <- (b-1)*log(s)-b*log(d)-lbeta(b,a)-(a+b)*log1p(s/d)+log(area)
    cat(-2,d,q,z,lp,direct,"\n")
}

for (mu in c(0,3)) {
    test <- t.test(c(1,2,1,2,3),mu=mu)
    cat(-3,mu,-test$statistic,test$parameter,min(1,3*test$p.value),"\n")
}
if (file.exists("quantiles.txt")) {
    inputs <- read.table(if (file.exists("quantiles-r.txt")) "quantiles-r.txt" else "quantiles.txt")
    for (i in seq_len(nrow(inputs))) {
        x <- inputs[i,]
        cat(-4,x$V1,x$V2,x$V3,conditional(x$V3,x$V1,x$V2),"\n")
    }
}

for (unit in c(1e-20,1,1e20)) {
    t <- t.test(c(1,3,2,1,2)*unit, numeric(5), paired=TRUE)
    cat(-5,unit,t$statistic,t$p.value,"\n")
}
for (value in c(0,2,-.3)) {
    stopifnot(sd(rep(value,10))==0)
}
for (p in c(.04,.026)) {
    cat(-6,p,p.adjust(c(p,0,NA,0,.6),method="BH")[1],"\n")
}
d <- rep(c(-1,0,1),80)+500
t <- t.test(d,numeric(length(d)))
cat(-7,1,t$statistic,t$parameter,log(2)+pt(-t$statistic,t$parameter,log.p=TRUE),"\n")
x <- 0:1199
y <- x+(x%%13)*2
for (m in c("pearson","spearman")) {
    r <- cor(x,y,method=m)
    df <- length(x)-2
    z <- abs(r)*sqrt(df/((1-r)*(1+r)))
    cat(-7,match(m,c("pearson","spearman"))+1,r,df,log(2)+pt(-z,df,log.p=TRUE),"\n")
}

for (n in c(30,240)) {
    gap <- if (n == 30) 10 else 500
    x <- rep(c(-1,0,1),n/3)
    y <- x+gap
    pair <- t.test(x,y)
    q <- abs(pair$statistic)*sqrt(2)
    d <- pair$parameter
    peak <- -.5*d*log1p(q^2/(2*d))
    angle <- function(t) exp(-.5*d*log1p(q^2/(2*d*cos(t)^2))-peak)
    lp <- peak + log(6/pi*integrate(angle,0,pi/6,rel.tol=2e-13)$value)
    tab <- aov(c(x,y,x+1/3)~factor(rep(1:3,each=n)))
    df <- df.residual(tab)
    f <- (mean(x)-mean(y))^2/(2*deviance(tab)/df/n)/2
    ss <- sum(vapply(list(x,y,x+1/3),function(a) sum((a-mean(a))^2),0.))
    direct <- (mean(x)-mean(y))^2/(2*ss/df/n)/2
    cat(-8,n,q,d,lp,log(2)+pt(pair$statistic,d,log.p=TRUE),pf(f,2,df,lower.tail=FALSE,log.p=TRUE),
        deviance(tab),ss,pf(direct,2,df,lower.tail=FALSE,log.p=TRUE),"\n")
}

groups <- list(c(1,3,1,2,4), c(3,3,4,2,4), c(2,1,2,3,5))
g <- factor(rep(1:3,each=5))
y <- unlist(groups)
model <- aov(y~g)
omnibus <- summary(model)[[1]]
welch <- t.test(groups[[1]], groups[[2]])
mse <- deviance(model)/df.residual(model)
tukey <- conditional(abs(diff(sapply(groups[1:2],mean)))/sqrt(mse/5),3,12)
df <- welch$parameter
q <- abs(welch$statistic)*sqrt(2)
angle <- function(theta) (1+q^2/(2*df*cos(theta)^2))^(-df/2)
gh <- 6/pi*integrate(angle,0,pi/6,rel.tol=5e-14)$value
cat(-9,omnibus[1,4],omnibus[1,5],omnibus[1,2]/sum(omnibus[,2]),tukey,min(1,3*welch$p.value),gh,pf(5/4/mse,2,12,lower.tail=FALSE),"\n")
for (x in list(c(80,7,.1),c(100,1.5,1e-4),c(100,99,.1),c(100,1e6,1e-4))) {
    k <- x[1]
    d <- x[2]
    u <- (k-1)/2
    bound <- log(k)+(k-1)*log(x[3]/sqrt(pi*d))+lgamma(d/2+u)-lgamma(d/2)
    stopifnot(bound < log(.Machine$double.eps/4))
    cat(-10,k,d,x[3],bound,"\n")
}

small <- c(0,.026,.6,NA)
cat(-11,sum(!is.na(small)),p.adjust(small,"holm")[2],p.adjust(small,"BH")[2],"\n")
