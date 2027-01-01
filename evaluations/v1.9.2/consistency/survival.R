library(survival)
options(digits=17)
for(n in c(48,96,160)){
  d <- read.csv(paste0("../cox/separation",n,"/sample.csv"))
  stopifnot(all(d$event==1),max(d$time[d$x==1])<min(d$time[d$x==0]))
  msg <- NULL
  fit <- withCallingHandlers(coxph(Surv(time,event)~x,d,ties="efron"),warning=function(w){msg<<-conditionMessage(w);invokeRestart("muffleWarning")})
  cat("separation",n,unname(coef(fit)),msg,"\n")
  gradient <- function(b) sum(vapply(d$time[d$x==1],function(t) { at <- d$time>=t; sum(d$x[at]==0)/(sum(d$x[at]==0)+exp(b)*sum(d$x[at]==1))},numeric(1)))
  cat("gradient",n,gradient(0),gradient(5),gradient(10),gradient(20),gradient(35),"\n")
  lr <- survdiff(Surv(time,event)~group,d)
  cat("logrank",n,lr$chisq,pchisq(lr$chisq,1,lower.tail=FALSE),"\n")
  for(case in c("comparison","overlap")){
      df <- read.csv(paste0("../cox/",case,n,"/sample.csv"))
      f <- coxph(Surv(time,event)~x,df,ties="efron",control=coxph.control(eps=1e-13,toler.chol=1e-15))
      cat(case,n,coef(f),sqrt(vcov(f)),unname(summary(f)$coefficients[,"Pr(>|z|)"]),"\n")
  }
}
for (k in c("0","100000","100000000","1000000000000")) {
    d <- read.csv(paste0("../cox/origin",k,"/sample.csv"))
    d$k <- d$x-min(d$x)
    f <- coxph(Surv(time,event)~k,d,ties="efron",control=coxph.control(eps=1e-13,toler.chol=1e-15))
    cat("origin",k,coef(f),sqrt(vcov(f)),unname(summary(f)$coefficients[,"Pr(>|z|)"]),"\n")
}
