options(digits=17)
for(k in c("scale1","scale100000000000000","scale1e+16","x10000","x100000000","x1000000000000","x36028797018963968","y1000000000000")){
   path <- paste0("exports/",k,"/scale.csv")
   d <- read.csv(if(file.exists(paste0("../",path)))paste0("../",path) else paste0("../extra-",path),colClasses=c("character","numeric"))
   ox <- if(startsWith(k,"x"))as.numeric(substring(k,2)) else 0
   oy <- if(startsWith(k,"y"))as.numeric(substring(k,2)) else 0
   s <- if(startsWith(k,"scale"))as.numeric(substring(k,6)) else 1
   d$u <- if (ox>2^53) as.numeric(substring(d$x,12))-as.numeric(substring(substring(k,2),12)) else (as.numeric(d$x)-ox)/s
   stopifnot(all(d$u==seq_len(nrow(d))))
   d$v <- d$y-oy
   model <- lm(v~u,d)
   trans <- matrix(c(1,0,-ox/s,1/s),2)
   out <- trans%*%coef(model)+c(oy,0)
   se <- sqrt(diag(trans%*%sandwich::vcovHC(model,type="HC3")%*%t(trans)))
   cat(k,out,se,"\n")
}
