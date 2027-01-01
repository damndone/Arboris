options(digits=17)
for (rep in 1:2) {
  t <- rep(0:39, rep)
  d <- aggregate(2*t+1, list(time=t), mean)
  model <- lm(x~time, d)
  cat(rep, coef(model)[2], sd(d$x), mean(d$x), tail(d$x,1)-head(d$x,1), "\n")
}
