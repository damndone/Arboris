version 18
set more off
args source precision
import delimited using "`source'", varnames(1) asdouble clear
egen unit = group(psu)
egen layer = group(stratum)
file open stats using "glm-stata.txt", write text
foreach case in full domain equal strata psu fpc exposure certainty remove adjust average jackknife brr provided bootstrap {
    preserve
    if inlist("`case'", "certainty", "remove", "adjust", "average") drop if unit == 16
    svyset unit [pw=weight], strata(layer)
    if "`case'" == "equal" svyset unit, strata(layer)
    if "`case'" == "strata" svyset _n [pw=weight], strata(layer)
    if "`case'" == "psu" svyset unit [pw=weight]
    if "`case'" == "fpc" svyset unit [pw=weight], strata(layer) fpc(fpc)
    if inlist("`case'", "certainty", "remove") svyset unit [pw=weight], strata(layer) singleunit(certainty)
    if "`case'" == "adjust" svyset unit [pw=weight], strata(layer) singleunit(centered)
    if "`case'" == "average" svyset unit [pw=weight], strata(layer) singleunit(scaled)
    if "`case'" == "jackknife" svyset [pw=weight], jkrweight(jk1-jk16, multiplier(.5)) vce(jackknife) dof(8)
    if "`case'" == "brr" svyset [pw=weight], brrweight(br1-br16) vce(brr) dof(8)
    if "`case'" == "provided" svyset [pw=weight], brrweight(rw1-rw11) vce(brr) dof(8)
    if "`case'" == "bootstrap" svyset [pw=weight], bsrweight(bs1-bs2000) vce(bootstrap) dof(8)
    local domain = cond("`case'" == "domain", ", subpop(subpop)", "")
    local offset = cond("`case'" == "exposure", "exposure(duration)", "")
    foreach model in logit probit poisson {
        if "`case'" == "exposure" & "`model'" != "poisson" continue
        local y = cond("`model'" == "poisson", "visits", "chosen")
        local method = cond("`case'" == "provided", "brr", "`case'")
        local prefix "`domain'"
        if "`precision'" != "single" & inlist("`method'", "brr", "jackknife", "bootstrap") local prefix " `method', saving(`case'-`model', double)"
        quietly svy`prefix': `model' `y' x1 x2, `offset' tolerance(1e-13) ltolerance(1e-13) nrtolerance(1e-13) iterate(200)
        matrix estimates = r(table)
        local i = 0
        foreach col in 3 1 2 {
            local ++i
            file write stats "`case' `model' `i' " (e(df_r))
            foreach row in 1 2 4 5 6 {
                file write stats " " %24.17g (estimates[`row',`col'])
            }
            file write stats _n
        }
    }
    restore
}
file close stats
if "`precision'" == "single" exit
foreach case in jackknife brr provided bootstrap {
    foreach model in logit probit poisson {
        use `case'-`model', clear
        export delimited using "`case'-`model'.csv", novarnames
    }
}
