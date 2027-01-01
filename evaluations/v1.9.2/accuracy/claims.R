options(digits=17)
m <- lm(y ~ low+high, read.csv("effects.csv"))
for (key in c("low","high")) {
  a <- coef(summary(m))[key,]
  cat(key,a[1],a[2],a[4],confint(m)[key,],"\n")
}
for (key in paste0("boundary",0:4)) {
  m <- lm(y ~ x+z, read.csv(paste0(key,".csv")))
  a <- coef(summary(m))["x",]
  cat(key,a[1],a[2],a[4],confint(m)["x",],"\n")
}
