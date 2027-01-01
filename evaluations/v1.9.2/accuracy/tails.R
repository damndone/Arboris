library(sandwich)
options(digits=17)
iv <- ivreg::ivreg(y~x1+xe|x1+z, data=read.csv("iv.csv"))
a <- read.csv("fe.csv")
m <- lm(y~x1+factor(g)+factor(time),a)
for (key in c("robust","unadjusted","kernel")) {
  V <- switch(key,robust=vcovHC(iv,type="HC0"),unadjusted=vcov(iv)*df.residual(iv)/nobs(iv),
              kernel=NeweyWest(iv,lag=6,prewhite=FALSE))
  for (i in 1:3) {
    b <- coef(iv)[i]
    se <- sqrt(V[i,i])
    cat(key,c("Intercept","x1","xe")[i],b,se,2*pnorm(-abs(b/se)),"\n")
  }
}
f <- fixest::feols(y~x1+i(time)|g,a,vcov=~g,fixef.tol=1e-10)
for (key in c("robust","unadjusted","clustered")) {
  fit <- if (key=="clustered") f else m
  df <- if (key=="clustered") length(unique(a$g))-1 else df.residual(m)
  se <- sqrt((if (key=="robust") vcovHC(m,type="HC1") else vcov(fit))["x1","x1"])
  b <- coef(fit)["x1"]
  cat(paste0("panel-",key),"x1",b,se,2*pt(-abs(b/se),df),"\n")
}
