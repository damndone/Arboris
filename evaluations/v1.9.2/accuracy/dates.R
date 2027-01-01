options(digits=17)
a <- haven::read_dta("visits.dta")
for (hour in c("00","05")) {
  moment <- as.POSIXct(paste0("2020-01-02 ",hour,":00:00"), tz="UTC")
  d <- a[which(a$at==moment),]
  fit <- lm(y~x,d)
  cat(hour, nrow(d), sum(d$rowid), sum(d$detail), coef(fit)[2], sqrt(sandwich::vcovHC(fit,type="HC1")[2,2]),"\n")
  stopifnot(all(d$rowid == seq_len(nrow(d))-1+ifelse(hour=="00",0,30)))
}

for (zone in c("Shanghai","New_York")) {
  d <- read.csv(paste0(zone, ".csv"))
  at <- as.POSIXct(sub("([+-][0-9]{2}):([0-9]{2})$", "\\1\\2", d$at),
                  format="%Y-%m-%d %H:%M:%OS%z", tz="UTC")
  ticks <- round(as.numeric(at)*1000)
  stopifnot(nrow(d)==60, all(d$rowid==0:59), all(ticks-ticks[1]==d$rowid*36e5+(d$rowid>=30)))
  fit <- lm(y~x, d, subset=!is.na(at))
  cat(zone, nobs(fit), sum(d$rowid), sum(d$detail), coef(fit)[2], sqrt(sandwich::vcovHC(fit,type="HC1")[2,2]),"\n")
}
