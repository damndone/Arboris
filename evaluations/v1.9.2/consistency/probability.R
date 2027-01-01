options(digits=17)
for (n in c(30,60,85)) {
  x <- 1:n
  y <- 5+2*x+((x-1)%%3-1)*.3
  m <- lm(y~x)
  for (method in c("HC1","HC3")) {
    t <- coef(m)[2]/sqrt(sandwich::vcovHC(m,type=method)[2,2])
    cat(n, method, t, 2*pt(-abs(t),n-2), pf(t*t,1,n-2,lower.tail=FALSE),"\n")
  }
}
