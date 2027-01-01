version 18
set more off
args source
import delimited using "`source'", varnames(1) asdouble clear
file open stats using "ordered-stata.txt", write text
foreach outcome of varlist three five {
    foreach link in logit probit {
        quietly o`link' `outcome' x, tolerance(1e-13) ltolerance(1e-14) nrtolerance(1e-13)
        scalar reduced = e(ll)
        quietly o`link' `outcome' x z, tolerance(1e-13) ltolerance(1e-14) nrtolerance(1e-13)
        scalar delta = 2*(e(ll)-reduced)
        quietly estat ic
        matrix ic = r(S)
        file write stats "`outcome' `link'"
        foreach value in e(ll) e(ll_0) e(chi2) e(p) ic[1,5] ic[1,6] e(r2_p) reduced delta chi2tail(1,delta) {
            file write stats " " %24.17g (`value')
        }
        matrix b = e(b)
        matrix v = e(V)
        forvalues j=1/`=colsof(b)' {
            file write stats " " %24.17g (b[1,`j'])
        }
        forvalues j=1/`=colsof(b)' {
            file write stats " " %24.17g (sqrt(v[`j',`j']))
        }
        file write stats _n
    }
}
file close stats
