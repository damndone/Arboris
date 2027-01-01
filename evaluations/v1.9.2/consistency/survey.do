version 18
set more off
set varabbrev off
file open o using "stata.txt", write text
foreach key in clean nest key split 0 2 4 6 8 12 {
    local section=cond(real("`key'")<.,"display","clusters")
    import delimited using "../`section'/`key'/sample.csv", asdouble varnames(1) clear
    egen primary_unit=group(stratum psu)
    egen s=group(stratum)
    quietly svyset primary_unit [pweight=wt], strata(s)
    quietly svy: regress y x
    assert e(N_psu)==8
    quietly lincom x
    file write o "`key' " %8.0f (e(N)) " " %8.0f (e(df_r)) " " %24.17g (r(estimate)) " " %24.17g (r(se)) " " %24.17g (r(p)) " " %24.17g (r(lb)) " " %24.17g (r(ub)) _n
}
import delimited using "../domain/integer/sample.csv", asdouble varnames(1) stringcols(2) clear
gen kept=parcel=="9007199254740993"
gen other=kept==0
gen all=1
assert kept==eligible
quietly svyset psu [pweight=wt]
foreach key in kept other all {
    quietly svy, subpop(`key'): regress y x
    quietly lincom x
    file write o "`key' " %8.0f (e(N_sub)) " " %8.0f (e(df_r)) " " %24.17g (r(estimate)) " " %24.17g (r(se)) " " %24.17g (r(p)) " " %24.17g (r(lb)) " " %24.17g (r(ub)) _n
}
file close o
