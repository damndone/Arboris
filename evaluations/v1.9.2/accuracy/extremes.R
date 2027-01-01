options(digits=17)
a <- read.csv("initial.csv")
a$first_treat[a$first_treat==min(a$first_treat[a$first_treat>0])] <- 1e308
a$d <- with(a,as.integer(first_treat>0 & time>=first_treat))
fit <- fixest::feols(y~d+x1+i(time)|g,a,vcov=~g,fixef.tol=1e-10)
cat(nobs(fit),sum(a$d),coef(fit)["d"],fixest::se(fit)["d"],"\n")
for (path in list.files(pattern="^rank.*csv$")) {
  r <- read.csv(path,colClasses=c("character","numeric"))
  x <- order(order(nchar(r$x),r$x,method="radix"))
  for (method in c("spearman","kendall")) {
    result <- cor.test(x,r$y,method=method,exact=method=="kendall")
    cat(path,method,result$estimate,result$p.value,"\n")
  }
}
