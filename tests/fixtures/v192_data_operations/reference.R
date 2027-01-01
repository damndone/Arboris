library(data.table)
library(jsonlite)
arguments <- commandArgs(trailingOnly = TRUE)
folder <- arguments[1]
read <- function(name) fread(file.path(folder, name), colClasses = list(character = c("unit", "label")), na.strings = "", encoding = "UTF-8")
left <- read("left.csv")
right <- read("right.csv")
rows <- function(table) unname(lapply(split(table, seq_len(nrow(table))), function(row) unname(as.list(row))))
join <- function(...) {
  joined <- merge(copy(left)[, order := .I], right, by = c("unit", "period"), sort = FALSE, ...)
  setorder(joined, unit, period, order, na.last = TRUE)
  rows(joined[, .(unit, period, value, weight)])
}
statistics <- left[, .(sum = sum(value, na.rm = TRUE), mean = mean(value, na.rm = TRUE), median = as.numeric(median(value, na.rm = TRUE)),
                       count = sum(!is.na(value)), std = sd(value, na.rm = TRUE)), by = unit]
unique_left <- unique(left[!is.na(unit) & !is.na(period)], by = c("unit", "period"))
wide <- dcast(unique_left, unit ~ period, value.var = "value")
long <- melt(wide, id.vars = "unit", variable.factor = FALSE)
shifted <- copy(left)[, `:=`(lagged = shift(value, 2), change = value - shift(value, 1))]
result <- list(
  versions = list(R = R.version.string, data.table = as.character(packageVersion("data.table"))),
  sort = rows(left[order(unit, -period, na.last = TRUE)]),
  merge_inner = join(), merge_left = join(all.x = TRUE), merge_right = join(all.y = TRUE), merge_outer = join(all = TRUE),
  group = rows(statistics),
  dedupe_first = rows(unique(left, by = c("unit", "period"))),
  dedupe_last = rows(unique(left, by = c("unit", "period"), fromLast = TRUE)),
  wide_names = names(wide), wide = rows(wide), long = rows(long),
  shift = rows(shifted[, .(lagged, change)]),
  filter = rows(left[value > 0.5 & unit != "b"])
)
write_json(result, file.path(folder, "reference.json"), auto_unbox = TRUE, na = "null", digits = NA, pretty = FALSE)
