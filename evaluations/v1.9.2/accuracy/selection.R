options(digits=17)
read <- function(name) read.csv(name, colClasses=c("integer","character","numeric","numeric"))
report <- function(code, d, model) {
  fit <- lm(model,d)
  cat(code,nobs(fit),sum(d$idx),coef(fit)["x"],sqrt(sandwich::vcovHC(fit,type="HC1")["x","x"]), "\n")
}
a <- read("categories.csv")
for (v in c("007","7")) report(v,subset(a,code!=v),y~x+factor(code))
b <- read("identifiers.csv")
for (v in unique(b$parcel)) report(v,subset(b,parcel==v),y~x)
