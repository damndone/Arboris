version 18
set more off
set varabbrev off
file open o using "stata.txt", write text
foreach key in x0 x2000 x10000 x100000 x1000000 x100000000 {
    import delimited using "../qr/`key'/sample.csv", asdouble varnames(1) clear
    if inlist("`key'","x0","x2000","x10000") {
        quietly qreg y x, quantile(.50)
        generate double loss=abs(y-(_b[_cons]+_b[x]*x))/2
        quietly summarize loss
        file write o "raw`key' " %24.17g (_b[_cons]) " " %24.17g (_b[x]) " " %24.17g (r(sum)) _n
    }
    quietly summarize x
    generate double u=x-r(mean)
    quietly qreg y u, quantile(.50)
    generate double loss2=abs(y-(_b[_cons]+_b[u]*u))/2
    quietly summarize loss2
    file write o "`key' " %24.17g (_b[u]) " " %24.17g (r(sum)) _n
}
foreach key in dependent constant {
    import delimited using "../qr/`key'/sample.csv", asdouble varnames(1) clear
    quietly qreg y x z
    file write o "`key' " %8.0f (e(rank)) " " %24.17g (_b[x]) " " %24.17g (_b[z]) " " %24.17g (_se[z]) _n
}
import delimited using "../qr/joint/sample.csv", asdouble varnames(1) clear
file write o "joint"
foreach q in 25 50 51 75 {
    quietly qreg y x, quantile(`q')
    scalar b`q' = _b[x]
    file write o " " %24.17g (b`q')
}
file write o _n
mata: y=st_data(.,"y")
import delimited using "../qr/indices.csv", asdouble varnames(nonames) clear
mata:
idx=st_data(.,.)
d=cols(idx)/2
percentiles=ceil(d*(.25,.5,.51,.75))
coeff=J(rows(idx),4,.)
for (k=1; k<=rows(idx); k++) {
    left=sort(y[idx[k,1..d]'],1)
    right=sort(y[idx[k,(d+1)..(2*d)]'],1)
    coeff[k,.]=(right[percentiles']-left[percentiles'])'
}
end
clear
set obs 499
foreach q in 25 50 51 75 {
    gen double q`q'=.
}
mata: st_store(.,.,coeff)
format %24.17g q*
export delimited using "paired-stata.csv", novarnames datafmt
foreach pair in "25 50 12" "50 51 23" "50 75 24" {
    tokenize `pair'
    gen double diff`3'=q`2'-q`1'
    quietly summarize diff`3'
    scalar s=r(sd)
    scalar delta=b`2'-b`1'
    quietly correlate q`2' q`1', covariance
    scalar covar=r(cov_12)
    file write o "joint`3' " %24.17g (delta) " " %24.17g (s) " " %24.17g (2*normal(-abs(delta/s))) " " %24.17g (sqrt(s^2+2*covar)) " " %24.17g (covar) _n
}
file close o
