# Covariance matrices in (intercept, slope) order, in the original equation units.
i <- 1:39
x <- (7*i) %% 13 - 6
z <- (5*i) %% 17 - 8
u <- (3*i*i + 2*i) %% 19 - 8
endog <- z + x + u
y <- 2*endog - x + u
w <- 1+i%%4
count <- (i*i+3*i)%%7
g <- rep(1:6, c(3,8,7,9,5,7))
emit <- function(name, a) cat(name, sprintf("%.17g", as.vector(t(a))), "\n")
weighted <- lm(u ~ x, weights=w)
for (m in paste0("HC", 0:3)) emit(paste0("WLS_",m),sandwich::vcovHC(weighted,type=m))
emit("WLS_CR1S",clubSandwich::vcovCR(weighted,cluster=g,type="CR1S"))
iv <- ivreg::ivreg(y ~ x + endog | x + z)
emit("IV_HC1",sandwich::vcovHC(iv,type="HC1"))
poisson <- glm(count ~ x, family=poisson(), control=glm.control(epsilon=1e-14))
emit("Poisson_HC0",sandwich::sandwich(poisson))
fe <- lm(u ~ x + factor(g))
for (m in c("HC2","HC3")) emit(paste0("DummyFE_",m),sandwich::vcovHC(fe,type=m)["x","x"])
