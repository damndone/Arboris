library(fixest)
out <- file("R.txt","w")
emit <- function(label, values) writeLines(paste(c(label, sprintf("%.17g",values)),collapse=" "),out)
for (key in c("regular","short","sparse","remote","before","fraction")) {
  d <- read.csv(paste0(key,".csv"))
  relative <- d$year-d$cohort
  periods <- sort(unique(relative[is.finite(relative)]))
  emit(paste0(key,"_continuous"), as.integer(all(diff(periods)==1) && -1 %in% periods))
  effects <- periods[periods != -1]
  z <- sapply(effects,function(e) as.numeric(relative %in% e))
  cols <- paste0("term",seq_along(effects))
  colnames(z) <- cols
  f <- as.formula(paste("y ~",paste(cols,collapse=" + "),"| unit + year"))
  fit <- feols(f, data=data.frame(d,z), cluster=~unit, ssc=ssc(adj=FALSE,cluster.adj=FALSE), fixef.tol=3e-12)
  stopifnot(identical(names(coef(fit)),cols))
  for (j in seq_along(effects)) emit(paste0(key,"_",j), c(effects[j],coef(fit)[j],se(fit)[j]))
  average <- as.numeric(effects>=0)/sum(effects>=0)
  emit(paste0(key,"_att"), c(sum(average*coef(fit)),sqrt(drop(average%*%vcov(fit)%*%average))))
}
writeLines("complete",out)
close(out)
