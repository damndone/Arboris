d=read.csv("../../limits01/limits.csv")
level=(1+d$coverage)/2
critical=qnorm(level)
has.df=!is.na(d$df)
critical[has.df]=qt(level[has.df], d$df[has.df])
distance=critical*d$se
both=d$critical*d$se
verify=function(name,delta) {
    finite=delta[is.finite(delta)]
    stopifnot(length(finite)>0)
    cat(name,length(finite),format(max(abs(finite)),digits=16),"\n")
    stopifnot(max(abs(finite))<1e-12)
}
stopifnot(all(is.finite(distance)),all(is.na(d$bandlo)==is.na(both)),all(is.na(d$bandhi)==is.na(both)))
verify("pointwise",c(d$estimate-distance-d$low,d$estimate+distance-d$high))
verify("simultaneous",c(d$estimate-both-d$bandlo,d$estimate+both-d$bandhi))
cat("complete\n")
