version 18
set more off
set varabbrev off
file open o using "stata.txt", write text
import delimited iv.csv, clear varnames(1) asdouble
gen t=_n
tsset t
foreach k in robust unadjusted kernel {
    local v=cond("`k'"=="kernel","hac nwest 6","`k'")
    quietly ivregress 2sls y x1 (xe=z), vce(`v')
    foreach j in _cons x1 xe {
        file write o "`k' `j' " %24.17g (_b[`j']) " " %24.17g (_se[`j']) " " %24.17g (2*normal(-abs(_b[`j']/_se[`j']))) _n
    }
}
import delimited fe.csv, clear varnames(1) asdouble
xtset g time
foreach k in robust unadjusted clustered {
    if "`k'"=="clustered" quietly xtreg y x1 i.time, fe vce(cluster g)
    else if "`k'"=="robust" quietly regress y x1 i.g i.time, vce(robust)
    else quietly regress y x1 i.g i.time
    file write o "panel-`k' x1 " %24.17g (_b[x1]) " " %24.17g (_se[x1]) " " %24.17g (2*ttail(e(df_r),abs(_b[x1]/_se[x1]))) _n
}
file close o
