version 18
set more off
args source
import delimited using "`source'", varnames(1) asdouble clear
file open stats using "aliases-stata.txt", write text
generate double u = round(x * 256)
generate double a = .
generate double b = .
mata: columns = st_addvar("double", ("col1","col2","col3"))
foreach kind in plain shift scale both fixed mix free {
    quietly replace a = u
    quietly replace b = 2*u
    if "`kind'" == "shift" {
        quietly replace a = u+2^43
        quietly replace b = u-8
    }
    if "`kind'" == "scale" quietly replace b = 2^(-55)*u
    if "`kind'" == "both" {
        quietly replace a = u+2^36
        quietly replace b = 2^40*(u-8)
    }
    if "`kind'" == "fixed" quietly replace b = -1e17
    if "`kind'" == "mix" quietly replace b = 3*u-5*z+1
    if "`kind'" == "free" quietly replace b = x
    mata: A = st_data(., ("a", "z", "b"))
    mata: A = A :- A[1,.]
    mata: A = A :/ (colmax(abs(A)) + (colmax(abs(A)) :== 0))
    display "`kind'"
    mata: rank(A), max(abs(A[,1] - A[,3])), svdsv(A)'
    mata: st_store(., columns, A)
    quietly regress three col1 col2 col3, noconstant
    scalar full = e(rank)
    file write stats "`kind' " (full)
    local columns col1 col2 col3
    foreach item of local columns {
        local other : list columns - item
        quietly regress three `other', noconstant
        file write stats " " (e(rank)==full)
    }
    file write stats _n
}
generate double twice = 2*x
foreach link in logit probit {
    quietly o`link' three x z twice, tolerance(1e-13) ltolerance(1e-14) nrtolerance(1e-13)
    file write stats "`link' " (3-e(df_m)) " " %24.17g (e(ll)) _n
}
file close stats
