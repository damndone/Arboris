version 18
set more off
clear
set obs 60
generate t=_n
generate unit=floor((t-1)/5)
generate region=floor((t-1)/30)
generate w=1
generate double residual=mod(t-1,3)-1
generate double y=5+2*t+residual*.3
generate double large=50+20*t+residual*3
svyset unit [pweight=w], strata(region)
file open out using "stata.txt", write text
foreach method in hc3 large survey classical hc1 cluster {
    if "`method'"=="hc3" quietly regress y t, vce(hc3)
    if "`method'"=="large" quietly regress large t, vce(hc3)
    if "`method'"=="survey" quietly svy: regress y t
    if "`method'"=="classical" quietly regress y t
    if "`method'"=="hc1" quietly regress y t, vce(robust)
    if "`method'"=="cluster" quietly regress y t, vce(cluster unit)
    lincom _cons + 32*t
    file write out "`method' " %24.17g (r(estimate)) " " %24.17g (r(se)) " " %24.17g (r(p)) " "
    local ref=cond("`method'"=="large",691,69.067)
    test _cons+32*t=`ref'
    file write out %24.17g (r(F)) " " %24.17g (r(p)) " " %24.17g (e(df_r)) _n
}
file close out
