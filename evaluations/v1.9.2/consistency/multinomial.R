library(nnet)
options(digits=17)
for (key in c("x0","x2000","x10000","x100000","x1000000","x100000000","x10000000000","small")){
   d <- read.csv(paste0("../nominal/",key,"/sample.csv"))
   d$y <- relevel(factor(d$y),"A")
   d$u <- if(key=="small") d$x*1e8 else d$x-mean(d$x)
   fit <- multinom(y~u,d,trace=FALSE,Hess=TRUE,reltol=1e-15,maxit=2000)
   stopifnot(fit$convergence==0)
   x <- model.matrix(~u,d)
   obs <- model.matrix(~y-1,d)[,-1]
   par0 <- as.vector(t(coef(fit)))
   par <- par0
   for (step in 1:4) {
       p <- exp(cbind(0,x%*%matrix(par,nrow=2)))
       p <- (p/rowSums(p))[,-1]
       score <- as.vector(t(x)%*%(obs-p))
       info <- Reduce("+",lapply(seq_len(nrow(d)),function(i) kronecker(diag(p[i,])-tcrossprod(p[i,]),tcrossprod(x[i,]))))
       par <- par+solve(info,score)
   }
   cat(key,par[2],par[4],sqrt(diag(solve(info)))[4],as.numeric(logLik(fit)),max(abs(par0-par)),max(abs(score)),"\n")
}
