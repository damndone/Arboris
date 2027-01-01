d <- read.csv("recode.csv", colClasses="character", na.strings="")
out <- file("r.txt", "w")
emit <- function(name, values) {
  writeLines(paste(c(name, ifelse(is.na(values), "_", as.character(values))), collapse=" "), out)
}
x <- as.integer(d$x)
flag <- as.logical(d$flag)
emit("mixed", ifelse(x == 3, 8, x))
emit("range", ifelse(x >= -4 & x <= 3, "007", ifelse(x >= 3 & x <= 7, "other", d$x)))
emit("unused", ifelse(is.na(x), 4, 8))
emit("blanks", ifelse(is.na(x), 5, ifelse(x >= 3 & x <= 7, NA, x)))
emit("words", ifelse(flag, "True", "False"))
emit("labeled", ifelse(flag, "1", "False"))
emit("displayed", ifelse(tolower(d$flag) == "true", "1", d$flag))
emit("upper", ifelse(toupper(d$flag) == "FALSE", "0", d$flag))
emit("logic", ifelse(is.na(flag), 2, as.integer(flag)))
big <- "9007199254740993"
top <- "18446744073709551615"
emit("wide", ifelse(d$token == "A", big, d$token))
emit("labels", ifelse(d$token == "A", big, "-2"))
emit("unsigned", ifelse(d$positive == "A", top, sub("^\\+", "", d$positive)))
emit("codes", ifelse(d$code == "A", big, d$code))
within_limit <- function(text) {
  digits <- sub("^-", "", text)
  nchar(digits) < 16 | (nchar(digits) == 16 & digits <= "9007199254740992")
}
emit("leftlimit", ifelse(within_limit(d$tick), 1, 2))
emit("rightlimit", ifelse(within_limit(d$negative), 1, 2))
emit("split", ifelse(is.na(d$maximum), "empty", ifelse(d$maximum == top, "top", d$maximum)))
emit("high", ifelse(d$maximum == "4", "8", d$maximum))
emit("entered", ifelse(d$positive == "A", top, as.character(as.integer(ifelse(d$positive == "A", NA, d$positive)))))
emit("wholecopy", ifelse(nchar(d$compound) > 15, d$compound, as.character(as.integer(ifelse(nchar(d$compound) > 15, NA, d$compound)))))
emit("truthcopy", ifelse(toupper(d$logical) %in% c("TRUE", "FALSE"), ifelse(as.logical(d$logical), "True", "False"), d$logical))
stopifnot(sprintf("%.0f", as.numeric(big)) != big, any(d$token == "-1", na.rm=TRUE),
          top > "09223372036854775807", any(x > 7, na.rm=TRUE))
for (why in c("fraction", "sign", "coverage")) emit(why, "refuse")
writeLines("complete", out)
close(out)
