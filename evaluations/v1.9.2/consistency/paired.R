suppressPackageStartupMessages(library(quantreg))
options(digits=17)
read_case <- function(k) read.csv(paste0("../qr/",k,"/sample.csv"))
for (key in c("x0","x2000","x10000","x100000","x1000000","x100000000")){
  d <- read_case(key)
  if(key %in% c("x0","x2000","x10000")){
    f <- rq(y~x,tau=.5,data=d)
    cat(paste0("raw",key),coef(f),sum(abs(resid(f)))/2,"\n")
  }
  d$u <- d$x-mean(d$x)
  f <- rq(y~u,tau=.5,data=d)
  cat(key,coef(f)[2],sum(abs(resid(f)))/2,"\n")
}
for(key in c("dependent","constant")){
  d <- read_case(key)
  mm <- model.matrix(~x+z,d)
  res <- tryCatch({rq(y~x+z,d,tau=.5);"estimated"},error=function(e)conditionMessage(e))
  cat(key,qr(mm)$rank,ncol(mm),res,"\n")
}
q <- c(.25,.5,.51,.75)
d <- read_case("joint")
f <- rq(y~x,tau=q,data=d)
b <- coef(f)[2,]
cat("joint",b,"\n")
idx <- as.matrix(read.csv("../qr/indices.csv",header=FALSE))
paired <- t(apply(idx,1,function(k) coef(rq(y~x,data=d[k,],tau=q))[2,]))
write.table(paired,file="paired-r.txt",col.names=FALSE,row.names=FALSE)
for (pair in list(c(1,2),c(2,3),c(2,4))) {
  i<-pair[1]; j<-pair[2]
  delta <- b[j]-b[i]
  u <- paired[,j]; v <- paired[,i]
  s <- sd(u-v)
  cat(paste0("joint",i,j),delta,s,2*pnorm(-abs(delta/s)),sqrt(var(u)+var(v)),cov(u,v),"\n")
}
