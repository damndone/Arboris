version 18
set more off
set varabbrev off
set type double
file open o using "Stata.txt", write text
foreach key in regular short sparse remote before fraction {
    import delimited using "`key'.csv", varnames(1) numericcols(_all) asdouble clear
    isid unit year
    egen pid = group(year)
    generate rel = year - cohort
    preserve
    drop if missing(rel)
    keep rel
    duplicates drop
    sort rel
    count if _n>1 & rel-rel[_n-1] != 1
    local adjacent = r(N) == 0
    count if rel == -1
    local valid = `adjacent' & r(N) == 1
    file write o "`key'_continuous `valid'" _n
    drop if rel==-1
    local K = _N
    forvalues j=1/`K' {
        scalar e`j' = rel[`j']
    }
    restore
    local terms
    local post
    local positive = 0
    forvalues j=1/`K' {
        generate d`j' = (rel == scalar(e`j'))
        local terms `terms' d`j'
        if scalar(e`j') >= 0 {
            local post `post' + d`j'
            local positive = `positive' + 1
        }
    }
    quietly summarize pid, meanonly
    local periods = r(max)
    quietly regress y `terms' i.unit i.pid, vce(cluster unit)
    local rank = e(N_clust) + `periods' - 1 + `K'
    scalar adj = sqrt((e(N)-`rank')/(e(N)-1)*(e(N_clust)-1)/e(N_clust))
    forvalues j=1/`K' {
        file write o "`key'_`j' " %24.17g (scalar(e`j')) " " %24.17g (_b[d`j']) " " %24.17g (_se[d`j']*adj) _n
    }
    quietly lincom (0 `post')/`positive'
    file write o "`key'_att " %24.17g (r(estimate)) " " %24.17g (r(se)*adj) _n
}
file write o "complete" _n
file close o
