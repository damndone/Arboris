options(digits=17)
queries <- read.csv("probes.csv")
for(id in sort(unique(queries$dataset))) {
    d <- read.csv(sprintf("data%d.csv",id))
    for(i in which(queries$dataset==id)) {
        test <- queries[i,]
        z <- paste0("z",seq_len(test$q))
        d$res <- d$y-test$b*d$x
        fit <- lm(reformulate(c("w",z),"res"),data=d)
        if(test$robust==1) {
            design <- model.matrix(fit)
            A <- solve(crossprod(design))
            V <- A %*% crossprod(design*resid(fit)) %*% A
            beta <- coef(fit)[z]
            stat <- as.numeric(crossprod(beta,solve(V[z,z,drop=FALSE],beta)))
            critical <- qchisq(.95,test$q)
        } else {
            restricted <- lm(res~w,data=d)
            stat <- anova(restricted,fit)$F[2]
            critical <- qf(.95,test$q,df.residual(fit))
        }
        cat(i,stat,critical,"\n")
    }
}
