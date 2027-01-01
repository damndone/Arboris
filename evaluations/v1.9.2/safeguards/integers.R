options(digits=17)
read <- function(key) read.csv(paste0(key, ".csv"), colClasses="character", na.strings="")
out <- file("R.txt", "w")
emit <- function(label, values) writeLines(paste(c(label, ifelse(is.na(values), ".", values)), collapse=" "), out)
left <- read("primary")
for (storage in c("signed", "unsigned")) {
  right <- read(storage)
  emit(paste0(storage, "_joined"), merge(left, right, by="key", all.x=TRUE)$token)
  emit(paste0(storage, "_stacked"), rbind(transform(left, token=NA_character_), right)$token)
  emit(paste0(storage, "_lagged"), c(NA, head(right$token,-1)))
  emit(paste0(storage, "_masked"), ifelse(right$token=="0", NA_character_, right$token))
}
analysis <- read("sample")
for (sample in c("exact", "legacy")) {
  keep <- if (sample=="exact") analysis$x != analysis$code else as.numeric(analysis$x) != as.numeric(analysis$code)
  emit(paste0(sample, "_rows"), analysis$id[keep])
  d <- data.frame(y=as.numeric(analysis$y[keep]), z=as.numeric(analysis$x[keep])/2^48)
  fit <- lm(y~z, data=d)
  emit(sample,sprintf("%.17g", c(coef(fit),sqrt(diag(sandwich::vcovHC(fit, type="HC1"))))))
}
writeLines("complete",out)
close(out)
