args <- commandArgs(trailingOnly = TRUE)
d <- as.data.frame(haven::read_dta(args[1]))
d[] <- lapply(d, as.numeric)
fit <- glm(renew_flag ~ spend_k + tenure_years, data = d, family = binomial(),
           control = glm.control(epsilon = 1e-13, maxit = 80))
x <- model.matrix(fit)
x1 <- x
x1[, "spend_k"] <- x1[, "spend_k"] + 10
p0 <- plogis(drop(x %*% coef(fit)))
p1 <- plogis(drop(x1 %*% coef(fit)))
gradient <- colMeans(x1 * (p1 * (1-p1)) - x * (p0 * (1-p0)))
v <- solve(crossprod(x, x * (p0*(1-p0))))
out <- data.frame(n = nrow(x), delta_in_column_units = 10,
                  estimate_pp = 100 * mean(p1-p0), se_pp = 100 * sqrt(drop(t(gradient) %*% v %*% gradient)),
                  ame_times_ten_pp = 1000 * coef(fit)[["spend_k"]] * mean(p0*(1-p0)))
options(digits=17)
write.table(out, args[2], sep="\t", row.names=FALSE, quote=FALSE)
