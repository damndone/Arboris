verify <- function(case, model, design, fit, f, dir) {
    raw <- read.table(file.path(dir, "glm-stata.txt"))
    stata <- raw[raw[[1]] == case & raw[[2]] == model, ]
    z <- model.matrix(f, design$variables)
    y <- model.response(model.frame(f, design$variables))
    offset <- if (case=="exposure") log(design$variables$duration) else 0
    w <- if (inherits(design, "svyrep.design")) design$pweights else as.numeric(weights(design))
    family <- fit$family
    refine <- function(b, weights) {
        for (step in 1:10) {
            eta <- drop(z %*% b) + offset
            mu <- family$linkinv(eta)
            a <- family$mu.eta(eta)/family$variance(mu)
            h <- a * family$mu.eta(eta)
            u <- (y - mu)*a
            if (family$link == "probit") h <- u * (u + eta)
            info <- crossprod(z, z * (weights * h))
            delta <- solve(info, crossprod(z, weights * u))
            if (max(abs(delta)) < 1e-13) return(b)
            b <- b + drop(delta)
        }
        stop("could not resolve the score")
    }
    linearized <- function(b) {
        eta <- drop(z %*% b) + offset
        mu <- family$linkinv(eta)
        a <- family$mu.eta(eta)/family$variance(mu)
        u <- (y - mu)*a
        h <- if (family$link == "probit") u*(u + eta) else a * family$mu.eta(eta)
        influence <- (z*u) %*% solve(crossprod(z, z*(w*h)))
        covariance <- vcov(svytotal(influence, design))
        if (case=="adjust") {
            psus <- rowsum(w * influence, design$variables$psu)
            strata <- design$variables$stratum[match(rownames(psus), design$variables$psu)]
            single <- psus[!duplicated(strata) & !duplicated(strata, fromLast=TRUE), ]
            covariance <- covariance - tcrossprod(single-colMeans(psus)) + tcrossprod(single)
        }
        covariance
    }
    refined <- refine(coef(fit), w)
    second <- refine(stata[[5]], w)
    stopifnot(max(abs(refined - second)) < 1e-12)
    if (inherits(design, "svyrep.design")) {
        rows <- as.matrix(weights(design, "analysis"))
        st <- read.csv(file.path(dir, paste0(case, "-", model, ".csv")), header=FALSE)
        st <- as.matrix(st[, ncol(st) - c(0, 2, 1)])
        rr <- fit$replicates
        refits <- function(b) t(vapply(seq_len(ncol(rows)), function(i) refine(b[i, ], rows[, i]), numeric(3)))
        v <- function(b) survey::svrVar(b, scale=design$scale, rscales=design$rscales, mse=FALSE)
        r2 <- refits(rr)
        s2 <- refits(st)
        stopifnot(max(abs(s2-r2)) < 1e-12)
        initial <- v(st)
        stopifnot(max(abs(v(rr)-vcov(fit))) < 1e-12)
        corrected <- v(r2)
        change <- c(max(abs(rr-r2)), max(abs(st-s2)))
    } else {
        initial <- linearized(stata[[5]])
        corrected <- linearized(refined)
        change <- c(max(abs(coef(fit)-refined)), max(abs(stata[[5]]-second)))
    }
    mismatch <- max(abs(sqrt(diag(initial))-stata[[6]]))
    cat(case, model, sprintf("%.12g", c(change, mismatch)), "\n", file="precision.txt", append=TRUE)
    stopifnot(mismatch < 1e-11)
    output(case, model, refined, corrected, df.residual(fit), "checked-r.txt")
    output(case, model, second, if (inherits(design, "svyrep.design")) v(s2) else linearized(second),
           stata[1, 4], "checked-stata.txt")
}
