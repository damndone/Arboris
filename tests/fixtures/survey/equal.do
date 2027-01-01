version 18
set more off
args source
import delimited using "`source'", varnames(1) asdouble clear
egen unit = group(psu)
egen stratum_id = group(stratum)
file open stats using "equal-stata.txt", write text
foreach design in strata psu both {
    if "`design'" == "strata" svyset _n, strata(stratum_id)
    if "`design'" == "psu" svyset unit
    if "`design'" == "both" svyset unit, strata(stratum_id)
    quietly svy: regress y x1 x2
    matrix estimates = r(table)
    local i = 0
    foreach col in 3 1 2 {
        local ++i
        file write stats "`design' `i' " (e(df_r))
        foreach row in 1 2 4 5 6 {
            file write stats " " %24.17g (estimates[`row',`col'])
        }
        file write stats _n
    }
}
file close stats
