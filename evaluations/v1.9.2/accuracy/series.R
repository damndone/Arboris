for (name in c("sample", "blank", "declared", "literal", "nonfinite", "underflow")) {
  df <- read.csv(paste0(name,".csv"), colClasses="character", na.strings=NULL)
  absent <- df$level == "" | (name == "declared" & df$level == "unavailable")
  val <- suppressWarnings(as.numeric(df$level))
  bad <- which(!absent & (!is.finite(val) | val <= 0))
  if (length(bad)) {
    cat(name, "invalid", bad, "\n")
  } else {
    ids <- order(as.Date(df$day))
    ids <- ids[!absent[ids]]
    delta <- 100*diff(log(val[ids]))
    cat(name, length(ids), length(delta), "\n")
    writeLines(sprintf("%d %d %.17g", head(ids,-1), tail(ids,-1), delta), paste0("r-", name, ".txt"))
  }
}
