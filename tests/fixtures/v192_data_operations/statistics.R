library(jsonlite)
folder <- commandArgs(trailingOnly = TRUE)[1]
a <- c(5.1, 4.9, 6.2, 5.8, 6.0, 5.5, 5.3, 6.7)
b <- c(4.1, 5.0, 4.4, 4.9, 5.2, 4.6)
c <- c(6.9, 7.1, 6.4, 7.7, 6.6)
t_row <- function(t) list(statistic = unname(t$statistic), p_value = t$p.value, df = unname(t$parameter), interval = as.numeric(t$conf.int))
fit <- anova(lm(value ~ group, data.frame(value = c(a, b, c), group = factor(rep(1:3, c(8, 6, 5))))))
cor_ab <- cor.test(a[1:6], b)
result <- list(
  version = R.version.string, a = a, b = b, c = c,
  one = t_row(t.test(a, mu = 5)), paired = t_row(t.test(a[1:6], b, paired = TRUE)),
  welch = t_row(t.test(a, b)), student = t_row(t.test(a, b, var.equal = TRUE)),
  anova = list(statistic = fit[1, "F value"], p_value = fit[1, "Pr(>F)"], between = fit[1, "Sum Sq"], within = fit[2, "Sum Sq"]),
  pearson = c(unname(cor_ab$estimate), cor_ab$p.value),
  variance = var(a), skewness = mean((a - mean(a))^3) / mean((a - mean(a))^2)^1.5,
  kurtosis = mean((a - mean(a))^4) / mean((a - mean(a))^2)^2
)
write_json(result, file.path(folder, "statistics.json"), auto_unbox = TRUE, digits = NA, pretty = FALSE)
