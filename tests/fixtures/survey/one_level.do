version 18
set more off
args source
import delimited using "`source'", varnames(1) asdouble clear
egen unit = group(psu)
egen layer = group(stratum)
svyset unit [pw=weight], strata(layer)
generate byte sector = 1
file open stats using "one_level-stata.txt", write text
foreach lost in 0 1 {
    preserve
    if `lost' {
        replace sector = 2 in 1
        replace x1 = . in 1
    }
    foreach model in logit probit poisson {
        local y = cond("`model'" == "poisson", "visits", "chosen")
        quietly svy: `model' `y' x1 i.sector
        quietly levelsof sector if e(sample), local(levels)
        assert "`levels'" == "1"
        assert e(N) == 80 - `lost'
        assert e(rank) == 2
        assert _se[1.sector] == 0
        file write stats "`model' " (e(N)) " rank " (e(rank)) " sector se " (_se[1.sector]) _n
    }
    restore
}
file close stats
