version 18
set more off
set varabbrev off
file open out using "stata.txt", write text
foreach f in full empty absent raw adjusted control_gap mixed staggered single {
    import delimited "`f'.csv", clear varnames(1) asdouble
    local adj = inlist("`f'","adjusted","control_gap")
    local controls ""
    if `adj' local controls "z"
    xtset id year
    quietly xtreg y d `controls' i.year, fe vce(cluster id)
    file write out "`f' main " (e(N)) " " %25.17g (_b[d]) " " %25.17g (_se[d]) _n
    if `adj' {
        gen event = cond(cohort>0,year-cohort,-1)
        levelsof event if event!=-1, local(events)
        local i 0
        foreach k of local events {
            local ++i
            gen lead`i' = event==`k'
        }
        foreach label in event controlled {
            local controls ""
            if "`label'"=="controlled" local controls "z"
            quietly xtreg y lead* `controls' i.year, fe vce(cluster id)
            local i 0
            foreach k of local events {
                local ++i
                file write out "`f' `label' `k' " %25.17g (_b[lead`i']) " " %25.17g (_se[lead`i']) _n
            }
        }
        continue
    }
    if inlist("`f'","absent","empty") continue
    levelsof cohort, local(groups)
    local n 0
    scalar denom = 0
    foreach g of local groups {
        foreach h of local groups {
            if `g'==0 | `g'==`h' continue
            local ++n
            quietly areg y d i.year if inlist(cohort,`g',`h') & (`h'==0 | cond(`g'<`h',year<`h',year>=`h')), absorb(id)
            scalar b`n'=_b[d]
            quietly areg d i.year if e(sample), absorb(id)
            scalar w`n'=e(N)*e(rss)
            scalar denom=denom+w`n'
        }
    }
    forvalues j=1/`n' {
        file write out "`f' pair `j' " %25.17g (b`j') " " %25.17g (w`j'/denom) _n
    }
}
file close out

import delimited "timing.dat", varnames(1) clear stringcols(2 3 6) asdouble
assert missing(real(typed))==(id==1)
gen double rounded=real(year)
quietly levelsof rounded
assert r(r)<9
gen double high = real(substr(year,1,strlen(year)-6))
quietly summarize high, meanonly
scalar origin = r(min)
gen double t = (high-origin)*1e6+real(substr(year,-6,.))
gen double first = (real(substr(cohort,1,strlen(cohort)-6))-origin)*1e6+real(substr(cohort,-6,.)) if cohort!="0"
gen d2 = (cohort!="0" & t>=first)
assert d2==d
quietly xtset id t
quietly xtreg y d2 i.t, fe
scalar effect=_b[d2]
import delimited "full.csv", varnames(1) clear asdouble
quietly xtset id year
quietly xtreg y d i.year, fe
assert abs(effect-_b[d])<1e-12
