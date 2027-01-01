out <- file("r.txt","w")
for (case in c("post","pre")) {
  d <- read.csv(paste0(case,".csv"))
  for (g in sort(unique(d$cohort[d$cohort > 0]))) {
    for (t in sort(unique(d$year))) {
      for (advance in 0:1) {
        for (base in 0:1) {
          for (later in 0:1) {
            fixed <- g - 1 - advance
            b <- if (base == 1 || t > fixed) fixed else t-1
            if (b == t || !(b %in% d$year)) next
            s <- subset(d, year==t, select=c(unit,cohort,y))
            p <- subset(d, year==b, select=c(unit,y))
            u <- merge(s,p,by="unit",suffixes=c("1","0"))
            keep <- u$cohort==g | u$cohort==0 | (later==1 & u$cohort > max(t,b)+advance)
            v <- u[keep,]
            shift <- v$y1-v$y0
            exposed <- v$cohort==g
            dx <- shift[exposed]
            dc <- shift[!exposed]
            vals <- c(length(dx),length(dc))
            if (length(dx)*length(dc) > 0) {
              err <- sqrt(var(dx)*(length(dx)-1)/length(dx)^2 + var(dc)*(length(dc)-1)/length(dc)^2)
              vals <- c(vals, mean(dx)-mean(dc), err)
            }
            key <- paste(case,advance,base,later,g,t,sep="_")
            writeLines(paste(c(key,sprintf("%.17g",vals)),collapse=" "),out)
          }
        }
      }
    }
  }
}
writeLines("complete",out)
close(out)
