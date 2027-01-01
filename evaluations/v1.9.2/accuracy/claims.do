version 18
set more off
import delimited using "effects.csv", varnames(1) asdouble clear
quietly regress y low high
file open out using "stata.txt", write text
foreach i in low high {
    quietly lincom `i'
    file write out "`i' " %24.17g (r(estimate)) " " %24.17g (r(se)) " " %24.17g (r(p)) " " %24.17g (r(lb)) " " %24.17g (r(ub)) _n
}
forvalues n = 0/4 {
    import delimited using "boundary`n'.csv", varnames(1) asdouble clear
    quietly regress y x z
    quietly lincom x
    file write out "boundary`n' " %24.17g (r(estimate)) " " %24.17g (r(se)) " " %24.17g (r(p)) " " %24.17g (r(lb)) " " %24.17g (r(ub)) _n
}
file close out
