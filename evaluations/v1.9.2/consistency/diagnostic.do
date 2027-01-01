version 18
set more off
set varabbrev off
import delimited using "probes.csv", clear varnames(1) asdouble
mkmat probe dataset q robust b, matrix(P)
file open checks using "stata.txt", write text
local prior = 0
forvalues i=1/`=_N' {
    local id=P[`i',2]
    local k=P[`i',3]
    local robust=P[`i',4]
    scalar beta=P[`i',5]
    if `id' != `prior' {
        quietly import delimited using "data`id'.csv", clear varnames(1) asdouble
        local prior=`id'
    }
    quietly generate double outcome=y-beta*x
    local z ""
    forvalues a=1/`k' {
        local z "`z' z`a'"
    }
    if `robust'==1 {
        quietly regress outcome w `z', vce(robust)
        quietly testparm `z'
        scalar stat=r(F)*`k'*e(N)/e(df_r)
        scalar critical=invchi2tail(`k',.05)
    }
    else {
        quietly regress outcome w `z'
        quietly testparm `z'
        scalar stat=r(F)
        scalar critical=invFtail(`k',e(df_r),.05)
    }
    assert !missing(critical,stat)
    file write checks "`i' " %26.17g (stat) " " %26.17g (critical) _n
    drop outcome
}
file close checks
exit, clear
