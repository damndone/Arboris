version 18
set more off
set varabbrev off
file open o using "stata.txt", write text
foreach n in 48 96 160 {
    import delimited using "../cox/separation`n'/sample.csv", asdouble varnames(1) clear
    sort time
    assert x==(_n<=_N/2) & event==1
    gen left1 = sum(x)-x
    gen left0 = sum(!x)-(!x)
    quietly stset time, failure(event==1)
    file write o "gradient `n'"
    foreach b in 0 5 10 20 35 {
        generate double contribution=(_N/2-left0)/(_N/2-left0+exp(`b')*(_N/2-left1)) if x==1
        quietly summarize contribution
        file write o " " %24.17g (r(sum))
        drop contribution
    }
    file write o _n
    quietly sts test group, logrank
    file write o "logrank `n' " %24.17g (r(chi2)) " " %24.17g (chi2tail(1,r(chi2))) _n
    foreach case in comparison overlap {
        import delimited using "../cox/`case'`n'/sample.csv", asdouble varnames(1) clear
        quietly stset time, failure(event==1)
        quietly stcox x, efron nolog tolerance(1e-12) ltolerance(1e-14) nrtolerance(1e-13)
        file write o "`case' `n' " %24.17g (_b[x]) " " %24.17g (_se[x]) " " %24.17g (2*normal(-abs(_b[x]/_se[x]))) _n
    }
}
foreach j in 0 100000 100000000 1000000000000 {
    import delimited using "../cox/origin`j'/sample.csv", asdouble varnames(1) clear
    quietly summarize x
    generate double k=x-r(min)
    quietly stset time, failure(event==1)
    quietly stcox k, efron nolog tolerance(1e-12) ltolerance(1e-14) nrtolerance(1e-13)
    file write o "origin `j' " %24.17g (_b[k]) " " %24.17g (_se[k]) " " %24.17g (2*normal(-abs(_b[k]/_se[k]))) _n
}
file close o
