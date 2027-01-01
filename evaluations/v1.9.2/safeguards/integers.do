version 18
set more off
set varabbrev off
set type double
file open o using "Stata.txt", write text
program define emit
    args label variable
    file write o "`label'"
    forvalues i=1/`=_N' {
        file write o " " (cond(missing(`variable'[`i']), ".", `variable'[`i']))
    }
    file write o _n
end
tempfile secondary
foreach storage in signed unsigned {
    import delimited using "`storage'.csv", varnames(1) stringcols(_all) clear
    save "`secondary'", replace
    generate str24 previous=token[_n-1]
    emit `storage'_lagged previous
    replace token="" if token=="0"
    emit `storage'_masked token
    import delimited using "primary.csv", varnames(1) stringcols(_all) clear
    preserve
    merge 1:1 key using "`secondary'", keep(master match) nogen
    sort key
    emit `storage'_joined token
    restore
    append using "`secondary'"
    emit `storage'_stacked token
}
foreach sample in exact legacy {
    import delimited using "sample.csv", varnames(1) stringcols(_all) clear
    if "`sample'"=="exact" {
        drop if x==code
    }
    else {
        drop if real(x)==real(code)
    }
    emit `sample'_rows id
    generate double z=real(x)/2^48
    generate double outcome=real(y)
    regress outcome z, vce(robust)
    file write o "`sample' " %24.17g (_b[_cons]) " " %24.17g (_b[z]) " " %24.17g (_se[_cons]) " " %24.17g (_se[z]) _n
}
file write o "complete" _n
file close o
exit, clear
