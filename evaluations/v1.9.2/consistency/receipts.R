options(digits=17)
d <- read.csv("inputs.csv")
for (i in unique(d$caseid)) {
    s <- d[d$caseid == i,]
    x <- s$amount[s$site == 0]
    y <- s$amount[s$site == 1]
    t <- tryCatch(t.test(x,y), error=function(e) NULL)
    if (is.null(t)) {
        stopifnot(var(x)==0,var(y)==0)
        cat(i,mean(x),mean(y),mean(y)-mean(x),"unavailable\n")
    } else {
        lp <- log(2)+pt(-abs(t$statistic),t$parameter,log.p=TRUE)
        cat(i,t$estimate,mean(y)-mean(x),t$statistic,t$parameter,t$p.value,lp,"\n")
    }
}
