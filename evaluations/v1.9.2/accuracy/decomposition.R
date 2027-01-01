library(fixest)
options(digits=17)
for (f in list.files(pattern="[.]csv$")) {
  a <- read.csv(f)
  f <- sub("[.]csv$","",f)
  adjusted <- f %in% c("adjusted", "control_gap")
  complete <- a
  if (adjusted) a <- a[!is.na(a$z),]
  a <- a[!is.na(a$y),]
  fit <- function(terms) feols(as.formula(paste0("y ~ ", terms, if (adjusted) " + z" else "", " + i(year) | id")),
                               data=a, vcov=~id, fixef.tol=1e-10, notes=FALSE)
  m <- fit("d")
  cat(f,"main", nobs(m), coef(m)["d"],se(m)["d"],"\n")
  if (adjusted) {
    complete$event <- with(complete,ifelse(cohort>0,year-cohort,-1))
    for (label in c("event", "controlled")) {
      ev <- feols(if(label=="event") y ~ i(event,ref=-1)+i(year) | id else y ~ i(event,ref=-1)+z+i(year) | id,
                  data=complete, vcov=~id, fixef.tol=1e-10, notes=FALSE)
      for (k in grep("event::",names(coef(ev)),value=TRUE))
        cat(f,label,sub("event::","",k),coef(ev)[k],se(ev)[k],"\n")
    }
  }
  if (adjusted || nrow(a) != length(unique(a$id))*length(unique(a$year))) next
  estimates <- weights <- NULL
  groups <- sort(unique(a$cohort))
  for (g in groups[groups>0]) for (h in setdiff(groups,g)) {
    b <- subset(a, cohort %in% c(g,h) & (h==0 | if(h>g) year<h else year>=h))
    b$y <- b$y - ave(b$y,b$id,FUN=function(x) x[1])
    tm <- lm(d ~ factor(id)+factor(year), b)
    estimates <- c(estimates,coef(lm(y ~ d+factor(id)+factor(year),b))["d"])
    weights <- c(weights,nrow(b)*deviance(tm))
  }
  for (k in order(estimates)) cat(f,"pair",k,estimates[k],weights[k]/sum(weights),"\n")
}

wide <- read.csv("timing.dat",colClasses="character")
stopifnot(identical(which(is.na(suppressWarnings(as.numeric(wide$typed)))),which(wide$id=="1")))
stopifnot(length(unique(wide$year))==9, length(unique(as.numeric(wide$year)))<9)
rebase <- function(text) {
  part <- nchar(text)-6
  high <- as.numeric(substr(text,1,part))
  (high-min(high))*1e6+as.numeric(substring(text,part+1))
}
on <- wide$cohort!="0"
times <- rebase(c(wide$year,wide$cohort[on]))
wide$year <- head(times,nrow(wide))
wide$d2 <- 0
wide$d2[on] <- as.numeric(wide$year[on]>=tail(times,sum(on)))
stopifnot(all(wide$d2==as.numeric(wide$d)))
original <- read.csv("full.csv")
stopifnot(identical(wide$year-min(wide$year),original$year-min(original$year)+0))
wide$id <- as.integer(wide$id)
full <- lm(as.numeric(y)~d2+factor(id)+factor(year),wide)
stopifnot(abs(coef(full)["d2"]-coef(lm(y~d+factor(id)+factor(year),original))["d"])<1e-12)
