version 18
set more off
set varabbrev off
gettoken method 0 : 0
gettoken outcome predictors : 0
timer clear
timer on 1
import delimited using "source.csv", varnames(1) clear asdouble case(preserve)
timer off 1
local rows = _N
timer on 2
if "`method'" == "hc3" {
    quietly regress `outcome' `predictors', vce(hc3)
}
else {
    quietly regress `outcome' `predictors'
}
timer off 2
quietly timer list
local edition = cond(c(MP), "MP", cond(c(SE), "SE", "IC"))
file open receipt using "stata.tsv", write
file write receipt %12.0f (`rows') _tab %12.0f (e(N)) _tab %12.0f (e(df_r)) _tab %12.6f (r(t1)) _tab %12.6f (r(t2)) _tab "Stata `edition' `c(stata_version)'" _n
foreach term in _cons `predictors' {
    local name = cond("`term'" == "_cons", "Intercept", "`term'")
    file write receipt "`name'" _tab %24.17g (_b[`term'])
    if "`method'" == "hc3" {
        file write receipt _tab %24.17g (_se[`term'])
    }
    file write receipt _n
}
file close receipt
