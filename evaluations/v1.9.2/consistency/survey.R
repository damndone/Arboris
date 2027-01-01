options(digits=17)
suppressPackageStartupMessages(library(survey))
measure <- function(key,design) {
  f <- svyglm(y~x,design=design)
  df <- degf(design)
  b <- coef(f)[["x"]]
  s <- sqrt(vcov(f)["x","x"])
  cat(key,nobs(f),df,b,s,2*pt(-abs(b/s),df),b-qt(.975,df)*s,b+qt(.975,df)*s,"\n")
}
for (key in c("clean","nest","key","split","0","2","4","6","8","12")) {
  section <- if (grepl("^[0-9]+$",key)) "display" else "clusters"
  d <- read.csv(paste0("../",section,"/",key,"/sample.csv"))
  stopifnot(nrow(unique(d[c("stratum","psu")]))==8)
  d$unit_id <- as.integer(interaction(factor(d$stratum),factor(d$psu),drop=TRUE))
  stopifnot(length(unique(d$unit_id))==8)
  measure(key,svydesign(~unit_id,weights=~wt,strata=~stratum,data=d,nest=TRUE))
}
d <- read.csv("../domain/integer/sample.csv",colClasses=c(parcel="character"))
d$keep <- d$parcel=="9007199254740993"
stopifnot(all(d$keep==(d$eligible==1)))
des <- svydesign(~psu,weights=~wt,data=d)
measure("kept",subset(des,keep))
measure("other",subset(des,!keep))
measure("all",des)
