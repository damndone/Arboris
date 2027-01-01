options(digits=17)
suppressPackageStartupMessages(library(survey))
d <- data.frame(t=1:60)
d$unit <- (d$t-1)%/%5
d$region <- (d$t-1)%/%30
d$w <- 1
d$error <- (d$t-1)%%3-1
d$y <- 5+2*d$t+d$error*.3
d$large <- 50+20*d$t+d$error*3
for (method in c("hc3","large","survey","classical","hc1","cluster")) {
    design <- svydesign(ids=~unit, strata=~region, weights=~w, data=d, nest=TRUE)
    model <- switch(method, survey=svyglm(y~t, design), large=lm(large~t,d), lm(y~t,d))
    v <- switch(method, survey=vcov(model), classical=vcov(model),
        cluster=sandwich::vcovCL(model,cluster=d$unit,type="HC1"),
        hc1=sandwich::vcovHC(model,type="HC1"),sandwich::vcovHC(model,type="HC3"))
    df <- switch(method,survey=degf(design),cluster=length(unique(d$unit))-1,df.residual(model))
    a <- c(1,32)
    estimate <- sum(a*coef(model))
    se <- sqrt(drop(a%*%v%*%a))
    value <- if(method=="large") 691 else 69.067
    f <- ((estimate-value)/se)^2
    cat(method, estimate,se,2*pt(-abs(estimate/se),df),f,pf(f,1,df,lower.tail=FALSE),df,"\n")
}
