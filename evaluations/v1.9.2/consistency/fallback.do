version 18
set more off
set varabbrev off
file open out using "stata.txt", write text
foreach n in 40 64 107 {
    clear
    quietly set obs `n'
    generate double x = _n
    generate byte y = x > floor(_N/2)
    foreach type in HC1 HC3 classical {
        local vce = cond("`type'"=="classical","ols",cond("`type'"=="HC1","robust","hc3"))
        quietly regress y x, vce(`vce')
        matrix C = e(V)
        quietly lincom x
        file write out "`n' `type' " %24.17g (r(estimate)) " " %24.17g (r(se)) " " %24.17g (r(p)) " " %24.17g (C[1,2]) " " %24.17g (C[2,2]) _n
    }
}
file close out
