suppressMessages({library(polars); library(DIDmultiplegtDYN)})
options(digits=17)
relative <- function(a,b) {
  split <- function(s) {
    sign <- ifelse(startsWith(s,"-"),-1,1)
    x <- paste0("0000000",sub("^-","",s))
    k <- nchar(x)-6
    list(hi=sign*as.numeric(substr(x,1,k)),lo=sign*as.numeric(substring(x,k+1)))
  }
  x <- split(a)
  y <- split(b)
  (x$hi-y$hi)*1e6+(x$lo-y$lo)
}
for (f in list.files(pattern="^linear.*csv$")) {
  a <- read.csv(f,colClasses="character")
  i <- seq_len(nrow(a))-1
  d <- data.frame(x=relative(a$x,a$x0),y=relative(a$y,a$y0),w=i%%4+1,unit=i%%12)
  d$z <- d$x+i%%5
  fit <- lm(y~x,d)
  wls <- survey::svyglm(y~x,design=survey::svydesign(ids=~unit,weights=~w,data=d))
  iv <- ivreg::ivreg(y~x|z,data=d)
  cat(f,coef(fit)[2],sqrt(sandwich::vcovHC(fit,type="HC3")[2,2]),summary(fit)$r.squared,
      cor(d$x,d$y),t.test(d$y~I(i%/%42))$statistic,anova(lm(y~factor(i%/%21),d))[1,4],
      coef(wls)[2],sqrt(vcov(wls)[2,2]),coef(iv)[2],sqrt(sandwich::vcovHC(iv,type="HC0")[2,2]),"\n")
}
for (f in list.files(pattern="^event.*csv$")) {
  d <- read.csv(f,colClasses=c(rep("integer",4),"character","character"))
  d$y <- relative(d$y,d$y0)
  d$u <- d$id+1
  d$ever <- as.numeric(d$cohort>0)
  cs <- did::att_gt(yname="y",tname="year",idname="u",gname="cohort",data=d,
                    est_method="dr",base_period="universal",bstrap=FALSE,cband=FALSE)
  fe <- fixest::feols(y~i(year,ever,ref=2003)|u+year,data=d,nthreads=1)
  plain <- lm(y~d+factor(id)+factor(year),d)
  twfe <- fixest::feols(y~d|id+year,data=d,vcov=~id,nthreads=1)
  cat(f,coef(plain)[2],sqrt(vcov(plain)[2,2]),coef(twfe)[1],sqrt(vcov(twfe)[1,1]),
      cs$att[cs$t>=2004],tail(coef(fe),5),"\n")
}
a <- read.csv("crossing.csv",colClasses=c("integer","integer","integer","character"))
origin <- ifelse(a$id<10,ifelse(a$year<2003,"-5000000000000000000","5000000000000000000"),"0")
for (mode in c("jump","noise")) {
  d <- a
  d$y <- relative(a$y,origin)/1e4
  if (mode=="jump") d$y <- d$y+as.numeric(origin)/1e18
  suppressMessages(invisible(capture.output(
    fit <- did_multiplegt_dyn(df=d,outcome="y",group="id",time="year",treatment="d",effects=3,placebo=2,
                              cluster="id",same_switchers=TRUE,graph_off=TRUE))))
  m <- rbind(fit$results$Placebos[2:1,],fit$results$Effects)
  cat(mode,m[,"Estimate"],m[,"SE"],"\n")
}
d <- read.csv("lineary6.csv",colClasses="character")
y <- relative(d$y,d$y0)
x <- relative(d$x,d$x0)
w <- wilcox.test(y,x,paired=TRUE,correct=FALSE,exact=FALSE)
n <- sum(y!=x)
cat("tests",t.test(y,mu=1)$statistic,t.test(y,x,paired=TRUE)$statistic,
    min(w$statistic,n*(n+1)/2-w$statistic),w$p.value,"\n")
