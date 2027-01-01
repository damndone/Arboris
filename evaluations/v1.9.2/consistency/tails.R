library(survival)
options(digits=17)
for(n in c(48,96,160,1400)){
  d <- data.frame(time=seq_len(n), event=1, g=seq_len(n)<=n/2)
  x <- survdiff(Surv(time,event)~g,d)$chisq
  cat("rank",n,x,pchisq(x,1,lower.tail=FALSE,log.p=TRUE),"\n")
}
for(df in c(100,300,999)){
  for(t in c(100,2000,100000)){
    cat("t",df,t,log(2)+pt(-t,df,log.p=TRUE),"\n")
  }
}
for(z in c(36,38,38.5,40))cat("z",z,log(2)+pnorm(-z,log.p=TRUE),"\n")
