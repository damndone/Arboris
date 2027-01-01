version 18
set more off
set varabbrev off
file open out using "stata.txt", write text
import delimited initial.csv, varnames(1) asdouble clear
quietly summarize first_treat if first_treat>0, meanonly
gen d=first_treat>r(min) & time>=first_treat
quietly count if d
local treated=r(N)
xtset g time
quietly xtreg y d x1 i.time, fe vce(cluster g)
file write out (e(N)) " `treated' " %24.17g (_b[d]) " " %24.17g (_se[d]) _n
local files : dir "." files "rank*.csv"
foreach path of local files {
    import delimited "`path'", varnames(1) stringcols(1) asdouble clear
    gen digits=strlen(x)
    sort digits x
    gen z=_n
    isid x
    isid y
    spearman z y
    file write out "`path' spearman " %24.17g (r(rho)) " " %24.17g (r(p)) " " %24.17g (r(p_tdist)) _n
    ktau z y
    file write out "`path' kendall " %24.17g (r(tau_b)) " "
    local n=_N
    local s=round(r(tau_b)*`n'*(`n'-1)/2)
    clear
    set obs `=`n'^`n''
    gen score=0
    gen draw=_n-1
    forvalues i=1/`n' {
        gen p`i'=mod(floor(draw/`n'^(`i'-1)),`n')
        forvalues j=1/`=`i'-1' {
            drop if p`i'==p`j'
            replace score=score+sign(p`i'-p`j')
        }
    }
    assert _N==round(exp(lnfactorial(`n')))
    count if abs(score)>=abs(`s')
    file write out %24.17g (r(N)/_N) _n
}
file close out
