# lm on a date, padded codes and a predictor around 1e12. Rscript generate_reference.R > reference_r.txt
d <- read.csv("data.csv", colClasses = c(zip = "character", code = "character"))
d$visit_date <- as.Date(d$visit_date)
fit <- lm(outcome ~ size + code + zip + visit_date + big, d, tol = 1e-14)
x <- model.matrix(fit)
scale <- apply(abs(x), 2, max)
z <- sweep(x, 2, scale, "/")
bread <- solve(crossprod(z))
meat <- crossprod(z * (residuals(fit) / (1 - hatvalues(fit))))
hc3 <- sqrt(diag(bread %*% meat %*% bread)) / scale
table <- summary(fit)$coefficients
for (name in rownames(table)) cat(name, sprintf("%.17g", c(table[name, 1], table[name, 2], hc3[name])), "\n")
