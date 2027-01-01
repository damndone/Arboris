options(digits=17)
suppressPackageStartupMessages(library(gmp))
for (k in 0:7) {
  x <- as.bigz(read.csv(sprintf("sample%d.csv", k), colClasses="character")$x)
  n <- length(x)
  ordered <- sort(x)
  d <- n*x-sum(x)
  variance <- as.numeric(as.bigq(sum(d^2), n^2*(n-1)))
  skew <- sqrt(n)*as.numeric(sum(d^3))/as.numeric(sum(d^2))^1.5
  kurt <- as.numeric(as.bigq(n*sum(d^4), sum(d^2)^2))
  ranks <- quantile(1:n, c(1,5,10,25,50,75,90,95,99)/100, type=2)
  cat(k, as.character(sum(x)), variance, skew, kurt,
      as.character(ordered[floor(ranks)] + ordered[ceiling(ranks)]), "\n")
}
