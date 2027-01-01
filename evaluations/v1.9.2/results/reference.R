options(digits=16,warn=1)
base = function(p) read.csv(paste0("../../inputs/",p,".csv"),stringsAsFactors=FALSE)
num = function(x) sprintf("%.15g",x)
emit = function(...) cat(paste(...,collapse=" "), "\n")
for (name in c("alias","exact","constant","postdrop","missing","separate","vacant","control","base")) {
 d=base(name)
 for(fam in c("logit","probit","poisson","rate")) {
  cols = c("x","z", if(name=="control") "w")
  y=if(fam %in% c("logit","probit")) "yes" else "visits"
  ff=reformulate(c(cols,if(fam=="rate")"offset(log(exposure))"),y)
  ok=complete.cases(d[,c(y,cols,if(fam=="rate")"exposure")])
  if(!sum(ok)) { emit(name,fam,0,"no-complete-cases"); next }
  X=model.matrix(ff,d[ok,])
  err=if(name=="constant") max(abs(X[,2]-1)) else if(name=="control") max(abs(X[,2]+X[,3]-X[,4])) else max(abs(X[,2]-2*X[,3]))
  fit=glm(ff,data=d,family=if(fam %in% c("logit","probit")) binomial(link=fam) else poisson())
  emit(name,fam,nobs(fit),qr(X)$rank,fit$rank,ncol(X),num(err),fit$converged,paste(names(coef(fit))[is.na(coef(fit))],collapse=","),paste(num(coef(fit)),collapse=","))
 }
}
d=base("continuous")
for (spec in list(amount~x+z,amount~z+twice,amount~z)) {
 fit=lm(spec,d)
 emit("continuous",deparse(spec),fit$rank,paste(num(coef(fit)),collapse=","))
}
d=base("units")
fit=MASS::glm.nb(visits~small,data=d,control=glm.control(epsilon=1e-13,maxit=100))
X=model.matrix(fit)
mu=fitted(fit)
k=fit$theta
Y=d$visits
Ibb=crossprod(X,X*as.vector(k*mu*(Y+k)/(mu+k)^2))
Ibk=as.vector(crossprod(X,-mu*(Y-mu)/(mu+k)^2))
Ikk=-sum(trigamma(Y+k)-trigamma(k)+1/k-1/(k+mu)+(Y-mu)/(mu+k)^2)
covariance=solve(rbind(cbind(Ibb,Ibk),c(Ibk,Ikk)))
emit("negative-binomial",num(k),num(coef(fit)[2]),"Fisher",num(sqrt(vcov(fit)[2,2])),"observed",num(sqrt(covariance[2,2])))
for (fam in c("poisson","rate","probit","logit")) {
 X=cbind(1,d$u)
 y=if(fam %in% c("probit","logit")) d$yes else d$visits
 theta=c(0,0)
 for(i in 1:20) {
    eta=drop(X%*%theta)+if(fam=="rate") log(d$exposure) else 0
    if (fam=="probit") {
       p=pnorm(eta)
       score=ifelse(y==1,dnorm(eta)/p,-dnorm(eta)/(1-p))
       info=score*(score+eta)
    } else if(fam=="logit") {
       p=plogis(eta);score=y-p;info=p*(1-p)
    } else {
       p=exp(eta);score=y-p;info=p
    }
    h=crossprod(X,X*info)
    delta=drop(solve(h,crossprod(X,score)))
    theta=theta+delta
    if(max(abs(delta))<1e-15)break
 }
 emit("score",fam,num(theta[1]),num(theta[2]),num(sqrt(solve(h)[2,2])),num(max(abs(delta))))
}
d=base("units")
fit=glm(yes~u,binomial(link="probit"),d,control=glm.control(epsilon=1e-14,maxit=200))
emit("probit",paste(num(coef(fit)),collapse=","),num(exp(coef(fit)[2])))
fprob=function(u) pnorm(coef(fit)[1]+coef(fit)[2]*u)
for (u in c(-2,-1,0,1)) {
 p=fprob(u); q=fprob(u+1)
 emit("probit-step",u,num(p),num(q),num(q-p),num((q/(1-q))/(p/(1-p))))
}
emit("probit-average",num(mean(fprob(d$u+1)-fprob(d$u))),num(mean(dnorm(predict(fit))*coef(fit)[2])))
fit=glm(yes~u,binomial(link="logit"),d,control=glm.control(epsilon=1e-14,maxit=200))
emit("logit",num(coef(fit)[2]),num(exp(coef(fit)[2])))
for(fam in c("poisson","rate","negative-binomial","negative-slope")) {
 f=switch(fam,poisson=visits~small,rate=visits~small+offset(log(exposure)),`negative-binomial`=visits~small,`negative-slope`=rare~small)
 fit=if(fam=="negative-binomial") MASS::glm.nb(f,data=d,control=glm.control(epsilon=1e-13,maxit=100)) else glm(f,data=d,family=poisson(),control=glm.control(epsilon=1e-14,maxit=200))
 beta=coef(fit)[2]
 se=if(fam=="negative-binomial") sqrt(covariance[2,2]) else sqrt(vcov(fit)[2,2])
 for (step in c(1,100)) {
  ci=exp(step*(beta+c(-1,1)*qnorm(.975)*se))
  emit(fam,"units",step,num(beta),num(se),num(exp(step*beta)),num(ci[1]),num(ci[2]),num(mean(fitted(fit))*expm1(beta*step)))
 }
}
d=base("clusters")
fit=lm(amount~x,d)
X=model.matrix(fit)
group=rowsum(X*resid(fit), d$firm)
bread=solve(crossprod(X))
g=nrow(group)
V=bread%*%crossprod(group)%*%bread*g/(g-1)*(nrow(X)-1)/(nrow(X)-ncol(X))
b=coef(fit)[2];s=sqrt(V[2,2])
emit("cluster",g,num(b),num(s),num(b-qt(.975,g-1)*s),num(b+qt(.975,g-1)*s))
emit("unadjusted",num(b),num(sqrt(vcov(fit)[2,2])),paste(num(confint(fit)[2,]),collapse=","))
d=base("survey")
s=survey::svydesign(ids=~psu,strata=~stratum,weight=~weight,nest=TRUE,data=d)
fit=survey::svyglm(y~x1+x2,design=s)
b=coef(fit)[2];se=sqrt(vcov(fit)[2,2]);df=survey::degf(s)
emit("survey-ols",df,num(b),num(se),num(b-qt(.975,df)*se),num(b+qt(.975,df)*se))
emit("version",R.version.string,as.character(packageVersion("MASS")),as.character(packageVersion("survey")))
d=base("event")
d$evt=ifelse(d$first>0,d$period-d$first,NA)
periods=seq(-6,5);periods=periods[periods!= -1]
colnames_=paste0("k",periods+6)
for(i in seq_along(periods)) d[[colnames_[i]]]=as.integer(!is.na(d$evt)&d$evt==periods[i])
fit=lm(reformulate(c(colnames_,"factor(firm)","factor(period)"),"amount"),data=d)
X=model.matrix(fit)
bread=solve(crossprod(X))
U=rowsum(X*resid(fit),d$firm)
G=nrow(U); N=nrow(X); K=ncol(X)-(G-1)
V=bread%*%crossprod(U)%*%bread*G/(G-1)*(N-1)/(N-K)
for (i in seq_along(periods)) {
 j=colnames_[i]; b=coef(fit)[j]; s=sqrt(V[j,j]); half=qt(.975,G-1)*s
 emit("event",periods[i],num(b),num(s),num(b-half),num(b+half))
}
d=base("flags")
f=glm(yes~binary,binomial(link="probit"),d,control=glm.control(epsilon=1e-13))
p0=mean(d$yes[d$binary==0]); p1=mean(d$yes[d$binary==1])
emit("binary-probit",num(p0),num(p1),num(p1-p0),num(coef(f)[2]),num(exp(coef(f)[2])),num(p1/(1-p1)/(p0/(1-p0))))
for (x in list(d,unique(base("units")))) {
 f=glm(yes~u,binomial(link="probit"),x,control=glm.control(epsilon=1e-13))
 g=glm(visits~small,poisson(),x,control=glm.control(epsilon=1e-13))
 emit("size",nrow(x),num(coef(f)[2]),num(coef(g)[2]),num(exp(100*coef(g)[2])))
}
s=base("onelevel")
s=s[complete.cases(s[,c("visits","x","sector","exposure")]),]
emit("onelevel",nrow(s),nlevels(factor(s$sector)),tryCatch({glm(visits~x+sector+offset(log(exposure)),poisson(),s);"accepted"},error=function(e)conditionMessage(e)))
d=base("survey")
for(family in list(binomial(link="logit"),binomial(link="probit"),poisson())) {
 y=if(family$family=="binomial") "chosen" else "visits"
 fit=glm(reformulate(c("x1","x2"),y),family,d,control=glm.control(epsilon=1e-13))
 des=survey::svydesign(ids=~psu,strata=~stratum,weights=~weight,nest=TRUE,data=d)
 sf=survey::svyglm(reformulate(c("x1","x2"),y),des,family=if(y=="chosen")quasibinomial(family$link) else quasipoisson(),control=glm.control(epsilon=1e-13))
 b=coef(sf)[2]
 emit("survey",family$link,num(coef(fit)[2]),num(b),num(sqrt(vcov(sf)[2,2])),num(exp(b)),num(weighted.mean(family$linkinv(predict(sf)+b)-family$linkinv(predict(sf)),d$weight)))
}
options(digits=16)
d=read.csv("../../inputs/clusters.csv")
m=lm(amount~x,d)
X=model.matrix(m)
bread=solve(crossprod(X))
u=X*residuals(m)
g=rowsum(u,d$firm)
G=nrow(g)
N=nrow(X)
k=ncol(X)
e=coef(m)[2]
for(nm in c("HC0","HC1","HC2","HC3","CR1")) {
 mtx=switch(nm,HC0=crossprod(u),HC1=crossprod(u)*N/(N-k),HC2=crossprod(u/sqrt(1-hatvalues(m))),HC3=crossprod(u/(1-hatvalues(m))),CR1=crossprod(g)*G/(G-1)*(N-1)/(N-k))
 se=sqrt((bread%*%mtx%*%bread)[2,2])
 df=if(nm=="CR1") G-1 else N-k
 cat(nm,N,e,se,df,2*pt(-abs(e/se),df),2*pnorm(-abs(e/se)),e+c(-1,1)*qt(.975,df)*se,"\n")
}
options(digits=16)
d=read.csv("../../inputs/units_id.csv")
g=glm(visits~small,family=poisson(),data=d,control=glm.control(epsilon=1e-13))
f=glm(visits~small+offset(log(exposure)),family=poisson(),data=d,control=glm.control(epsilon=1e-13))
b=glm(yes~u,family=binomial(),data=d,control=glm.control(epsilon=1e-13))
for (id in c("g","f","b")) {
 z=get(id)
 cat("criteria",id,logLik(z)[1],AIC(z),BIC(z),deviance(z)-df.residual(z)*log(nobs(z)),deviance(z)-df.residual(z)*log(nobs(z))-BIC(z),"\n")
}
cat("complete\n")
