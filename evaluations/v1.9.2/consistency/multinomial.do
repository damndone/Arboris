version 18
set more off
set varabbrev off
file open o using "stata.txt", write text
foreach key in x0 x2000 x10000 x100000 x1000000 x100000000 x10000000000 small {
    import delimited using "../nominal/`key'/sample.csv", asdouble varnames(1) clear
    encode y, generate(cat)
    assert cat==1 if y=="A"
    quietly summarize x
    generate double u=cond("`key'"=="small",x*1e8,x-r(mean))
    quietly mlogit cat u, baseoutcome(1) nolog tolerance(1e-12) ltolerance(1e-14) nrtolerance(1e-13)
    assert e(converged)
    matrix coef = e(b)
    matrix v = e(V)
    file write o "`key' " %24.17g (_b[B:u]) " " %24.17g (_b[C:u]) " " %24.17g (_se[C:u]) " " %24.17g (e(ll)) _n
}
file close o
