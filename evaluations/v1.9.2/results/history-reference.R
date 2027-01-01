options(digits=16, warn=1)
load_data = function(n) read.csv(paste0("../../inputs/", n, ".csv"))
emit = function(name, ...) cat(name, sprintf("%.16g", c(...)), "\n")
d = load_data("units")
for(kind in c("all","distinct")){
  z = if(kind=="distinct") unique(d) else d
  counts = glm(visits ~ small, z, family=poisson(), control=glm.control(epsilon=1e-13, maxit=100))
  binary = glm(yes ~ u, z, family=binomial(link="probit"), control=glm.control(epsilon=1e-13, maxit=100))
  emit(paste0(kind,"-glm"), nrow(z), coef(counts)[2], coef(binary)[2])
  X = model.matrix(binary)
  theta = coef(binary)
  for(i in 1:10){
    eta = drop(X %*% theta)
    s = ifelse(z$yes==1, dnorm(eta)/pnorm(eta), -dnorm(eta)/pnorm(-eta))
    delta = solve(crossprod(X,X*(s*(eta+s))),crossprod(X,s))
    theta = theta + drop(delta)
    if(max(abs(delta)) < 1e-15) break
  }
  stopifnot(max(abs(delta)) < 1e-15)
  emit(kind, nrow(z), coef(counts)[2], theta[2])
}
fit = glm(visits ~ small + offset(log(exposure)), d, family=poisson(), control=glm.control(epsilon=1e-13))
emit("effects",coef(fit)[2] * mean(fitted(fit) / d$exposure), coef(fit)[2] * mean(fitted(fit)))
d = load_data("clusters")
fit = lm(amount ~ x, d)
X = model.matrix(fit)
n = nrow(X)
bread = solve(crossprod(X))
scores = X * residuals(fit)
firm = rowsum(scores, d$firm)
g = nrow(firm)
hc = bread %*% crossprod(scores) %*% bread * n / (n-2)
cluster = bread %*% crossprod(firm) %*% bread * (n-1) / (n-2) * g / (g-1)
b = coef(fit)[2]
for(case in c("hc1", "cluster", "normal")){
  v = if(case=="hc1") hc else cluster
  df = switch(case, hc1=n-2, cluster=g-1, normal=Inf)
  se = sqrt(v[2,2])
  emit(case,b,se,2*pt(-abs(b/se),df), b + qt(c(.025,.975),df)*se)
}
d = load_data("flags")
for(kind in c("probit","indicator","logit","count","rate")){
  xs = if(kind=="indicator") d$binary else d$u
  X = cbind(1, xs)
  y = if(kind %in% c("count","rate")) d$visits else d$yes
  theta = c(0,0)
  for(i in 1:30){
    eta = drop(X %*% theta)
    if(kind %in% c("probit","indicator")){
      first = dnorm(eta)
      second = -eta * first
      score = ifelse(y==1, first/pnorm(eta), -first/pnorm(-eta))
      info = score * (eta + score)
    } else if(kind=="logit"){
      p = plogis(eta)
      first = p*(1-p)
      second = first*(1-2*p)
      score = y-p
      info = first
    } else {
      first = second = exp(eta)
      info = if(kind=="rate") first*d$exposure else first
      score = y-info
    }
    covariance = solve(crossprod(X, X*info))
    delta = covariance %*% crossprod(X,score)
    if(max(abs(delta)) < 1e-15) break
    theta = theta + drop(delta)
  }
  stopifnot(max(abs(delta)) < 1e-15)
  estimate = theta[2]*mean(first)
  gradient = theta[2]*colMeans(X*second) + c(0,mean(first))
  se = sqrt(drop(t(gradient)%*%covariance%*%gradient))
  emit(paste0("derivative-",kind),estimate,se,estimate+qnorm(c(.025,.975))*se,2*pnorm(-abs(estimate/se)))
  if(kind=="indicator") emit("change",pnorm(sum(theta))-pnorm(theta[1]))
}
cat("complete\n")
