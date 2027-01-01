options(digits=17)
read_delta <- function(x){
  digits <- gsub("\\.","",sub("(\\.0|e0)$","",sub("e15$","",x)))
  stopifnot(all(nchar(digits)==16), length(unique(substr(digits,1,8)))==1)
  suffix <- as.numeric(substr(digits,9,16))
  suffix-min(suffix)
}
for (key in c("plain","dot","scientific","e0","mix")) {
   d <- read.csv(paste0("../inputs/9007199254740992-",key,"/sample.csv"),colClasses=c("numeric","character","numeric"))
   d$k <- read_delta(d$x)
   m <- lm(y~k,d)
   b <- coef(summary(m))[2,]
   q <- quantile(d$k,c(0.25,0.5),type=2)
   cat(key,nrow(d),b[1],b[2],b[4],sd(d$k),cor(d$k,d$y),sum(d$k==0),sum(d$k>=q[[2]]),sum(d$k<=q[[1]]),"\n")
}
for (key in c("scale1","x1000000000000")) {
   d <- read.csv(paste0("../exports/",key,"/scale.csv"))
   x0 <- min(d$x)
   f <- lm(y~I(x-x0),d)
   cat(key,coef(f)[2],coef(f)[1]-coef(f)[2]*x0,"\n")
}
for(k in c(36,38,40)){
   d <- read.csv(paste0("../extremes/",k,"/sample.csv"))
   f <- ivreg::ivreg(y~x1+xe|x1+z,data=d)
   b <- coef(f)[["x1"]]
   se <- sqrt(sandwich::vcovHC(f,type="HC0")["x1","x1"])
   cat(paste0("z",k),b,se,b/se,log(2)+pnorm(-abs(b/se),log.p=TRUE),"\n")
}
