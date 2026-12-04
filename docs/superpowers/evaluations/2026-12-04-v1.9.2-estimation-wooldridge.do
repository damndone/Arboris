args source destination
set type double
import delimited "`source'", varnames(1) asdouble clear
keep in 1/64
drop in 5
foreach target in d1 d2 {
    quietly regress `target' w z2 z1 z3
    predict double e_`target', residuals
}
file open results using "`destination'", write text
foreach m in 1 2 {
    local variables "d1"
    local residuals "e_d1"
    if `m' == 2 {
        local variables "d2 d1"
        local residuals "e_d2 e_d1"
    }
    quietly regress y w `variables' `residuals', vce(robust)
    scalar correction = e(df_r)/e(N)
    quietly test `residuals'
    scalar W = r(F)*r(df)/correction
    file write results %1.0f (`m') " " %24.17e (W) " " %24.17e (chi2tail(`m', W)) _n
}
file close results
