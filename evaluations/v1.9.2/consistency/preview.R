options(digits=17)
suppressPackageStartupMessages(library(gmp))
for (k in 0:11) {
    d <- read.csv(sprintf("sample%d.csv", k), colClasses="character")
    x <- as.bigz(sub("([.]0|e0)$", "", d$x[nzchar(d$x)]))
    digits <- as.character(x)
    diff <- as.numeric(x-x[1])
    cat(k, length(x), length(unique(digits)), as.character(sum(x)), sd(diff), "\n")
}
