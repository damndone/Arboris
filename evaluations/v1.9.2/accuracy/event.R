library(fixest)
options(digits=17, warn=1)
for (f in list.files(pattern="csv$")) {
  d <- read.csv(f)
  d$u <- d$id + 1
  d$g <- ifelse(d$cohort == 0, 1e4, d$cohort)
  scale <- switch(f, "tiny.csv"=1e-12, "large.csv"=1e6, 1)
  d$value <- (d$y - ave(d$y, d$id, FUN=function(x) x[1])) / scale
  m <- feols(value ~ sunab(g, year, no_agg=TRUE) | u+year, d, nthreads=1,
             fixef.tol=10001*.Machine$double.eps, demeaned=TRUE)
  tags <- do.call(rbind, strsplit(names(coef(m)), ":+"))
  cohort <- as.numeric(tags[,4])
  event <- as.numeric(tags[,2])
  x <- m$X_demeaned
  scores <- rowsum(x*resid(m), d$u)
  v <- crossprod(scores %*% solve(crossprod(x)))
  if (any(resid(m)!=0)) {
    check <- sandwich::vcovCL(m, cluster=d$u, type="HC0", cadjust=FALSE)
    stopifnot(max(abs(v-check)) < 1e-12)
  }
  for (j in seq_along(event))
    cat(f,"sa",cohort[j],cohort[j]+event[j],coef(m)[j],sqrt(v[j,j]),"\n")
  post <- event>=0
  cat(f,"sa 0 0",mean(coef(m)[post]),max(abs(resid(m))),"\n")
  if(f=="ragged.csv") next
  for (method in c("dr","ipw","reg")) {
    cs <- did::att_gt(yname="value",tname="year",idname="u",gname="cohort",data=d,
                      est_method=method,base_period="universal",bstrap=FALSE,cband=FALSE)
    for(j in which(cs$t != cs$group-1))
      cat(f,method,cs$group[j],cs$t[j],cs$att[j],sqrt(sum(cs$inffunc[,j]^2))/cs$n,"\n")
    v <- did::aggte(cs,type="simple")
    cat(f,method,"0 0",v$overall.att,sqrt(sum(v$inf.function$simple.att^2))/cs$n,"\n")
  }
}
