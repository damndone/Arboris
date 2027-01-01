options(digits=16)
d=read.csv("../../inputs/units_id.csv")
control=glm.control(epsilon=1e-13, maxit=200)
index=glm(yes~u,family=binomial("probit"),data=d,control=control)
fixed=glm(visits~small,family=MASS::negative.binomial(theta=2),data=d,control=control)
joint=MASS::glm.nb(visits~small,data=d,control=control)
for (model in c("index","fixed","joint")) {
    z=get(model)
    cat(model,logLik(z)[1],AIC(z),BIC(z),attr(logLik(z),"df"),"\n")
}
objective=function(b) {
    mu=exp(b[1]+b[2]*d$small/100)
    -sum(dnbinom(d$visits, size=mu/exp(b[3]), mu=mu, log=TRUE))
}
opt=optim(c(0,0,0),objective,method="Nelder-Mead",control=list(maxit=2000,reltol=1e-15))
stopifnot(opt$convergence==0)
cat("constant",-opt$value,2*opt$value+6,2*opt$value+3*log(nrow(d)),3,"\n")
d$prop=.1+.8*d$yes
d$partial=.1+.8*d$visits
for (kind in c("binary","count")) {
    z=if (kind=="binary") glm(prop~small+exposure,data=d,family=quasibinomial(),control=control) else
        glm(partial~small+exposure,data=d,family=quasipoisson(),control=control)
    cat("quasi",kind,coef(z)["small"],is.na(AIC(z)),"\n")
}
for (size in c(10,100)) {
    d$success=round(d$prop*size)
    z=glm(cbind(success,size-success)~small+exposure,data=d,family=binomial(),control=control)
    r=update(z,.~.-small)
    cat("trials",size,coef(z)["small"],2*as.numeric(logLik(z)-logLik(r)),"\n")
}
z=glm(visits~small+yes+offset(log(exposure)),family=poisson(),data=d,control=control)
r=update(z,.~.-yes)
cat("matched exposure",2*as.numeric(logLik(z)-logLik(r)),"\n")
cat("complete\n")
