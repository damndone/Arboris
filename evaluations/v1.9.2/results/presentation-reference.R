options(digits=17)
emit = function(label, v) cat(label, sprintf("%.17g", v), "\n")
input = function(name) read.csv(paste0("../../inputs/",name,".csv"))
fixture = function(name) read.csv(paste0("../../../../tests/fixtures/", name, ".csv"))
d = fixture("ordered_cut_points/ordered")
d$y = ordered(d$three)
for (link in c("probit","logit")) {
    fit = ordinal::clm(y ~ x + z, data=d, link=link, control=ordinal::clm.control(gradTol=1e-12,maxIter=200))
    prob = predict(fit, newdata=d[c("x","z")], type="prob")$fit
    for (level in colnames(prob)) emit(paste(link,level,sep="-"),prob[,level])
}
d = input("flags")
ctrl = glm.control(epsilon=1e-13,maxit=100)
emit("probit",fitted(glm(yes ~ binary,data=d,family=binomial("probit"),control=ctrl)))
emit("logit",fitted(glm(yes ~ u,data=d,family=binomial(),control=ctrl)))
emit("log",fitted(glm(visits ~ tiny,data=d,family=poisson(),control=ctrl)))
emit("rate",fitted(glm(visits ~ small + offset(log(exposure)),data=d,family=poisson(),control=ctrl)))
d = input("exact")
emit("reduced",coef(glm(visits ~ z,data=d,family=poisson(),control=ctrl)))
d = input("event")
for (method in c("simple", "interaction")) emit(paste0(method, "-size"), c(length(unique(d$firm)), nrow(d)))
groups = sort(unique(d$first[d$first>0]))
est = plain = weights = numeric()
for (g in groups) {
    base = subset(d, period==g-1 & first %in% c(0,g))
    treated = as.numeric(base$first==g)
    odds = exp(predict(glm(treated ~ x, data=base, family=binomial(), control=ctrl)))
    stopifnot(max(odds/(1+odds))<.995)
    for (t in g:max(d$period)) {
        post = subset(d,period==t)
        change = post$amount[match(base$firm,post$firm)] - base$amount
        residual = change - predict(lm(change ~ x,data=base,subset=treated==0),newdata=base)
        est = c(est,mean(residual[treated==1])-weighted.mean(residual[treated==0],odds[treated==0]))
        plain = c(plain,mean(change[treated==1])-mean(change[treated==0]))
        weights = c(weights,sum(treated))
    }
}
emit("dr-cells",est)
emit("saturated-cells",plain)
emit("dr",weighted.mean(est,weights))
emit("saturated",weighted.mean(plain,weights))
d = fixture("dcdh/panel_nonabsorbing")
emit("switching-size", c(length(unique(d$id)), nrow(d)))
d = d[order(d$id,d$year),]
stopifnot(all(d$d[d$year==min(d$year)]==0),all(table(d$id,d$year)==1))
start = tapply(d$year,d$id,function(t) max(t)+1)
active = subset(d,d==1)
by.id = tapply(active$year,active$id,min)
start[names(by.id)] = by.id
series = split(d$y,d$year)
out = numeric()
for (h in 0:2) {
    values = n = numeric()
    for (g in unique(start[start+2<=max(d$year)])) {
        dy = series[[as.character(g+h)]] - series[[as.character(g-1)]]
        values = c(values,mean(dy[start==g])-mean(dy[start>g+h]))
        n = c(n,sum(start==g))
    }
    out = c(out,weighted.mean(values,n))
}
emit("switching",c(out,mean(out)))
cat("complete\n")
