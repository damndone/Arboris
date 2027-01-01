suppressMessages({library(polars); library(DIDmultiplegtDYN)})
options(digits=17)
set.seed(485)
cat("DIDmultiplegtDYN",as.character(packageVersion("DIDmultiplegtDYN")),"\n")
for (input in list.files(pattern="\\.csv$")) {
  d <- read.csv(input)
  if (!"cl" %in% names(d)) d$cl <- d$id
  suppressMessages(invisible(capture.output(
    fit <- did_multiplegt_dyn(df=d,outcome="y",group="id",time="year",treatment="d",effects=3,placebo=2,
                              cluster="cl",same_switchers=TRUE,graph_off=TRUE))))
  results <- fit$results
  mat <- rbind(results$Placebos[2:1,],results$Effects)
  for(k in seq_len(nrow(mat))) {
    cat(input,c(-3,-2,0,1,2)[k],as.numeric(mat[k,c("Estimate","SE","Switchers")]),"\n")
  }
}
