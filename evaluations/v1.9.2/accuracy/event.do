version 18
set more off
set varabbrev off
set type double
file open out using "stata.txt", write text
local files : dir "." files "*.csv"
foreach f of local files {
    import delimited "`f'", varnames(1) asdouble clear
    scalar unit = cond("`f'"=="tiny.csv",1e-12,cond("`f'"=="large.csv",1e6,1))
    bysort id (year): gen value=(y-y[1])/unit
    local cells
    local post
    levelsof cohort if cohort>0, local(groups)
    levelsof year, local(periods)
    foreach g of local groups {
        foreach t of local periods {
            if `t'==`g'-1 continue
            gen c`g'_`t'=cohort==`g' & year==`t'
            local cells `cells' c`g'_`t'
            if `t'>=`g' local post `post' c`g'_`t'
        }
    }
    quietly regress value `cells' i.year i.id
    scalar rdf=e(df_r)
    quietly regress value `cells' i.year i.id, vce(cluster id)
    scalar adj=sqrt((e(N_clust)-1)/e(N_clust)*rdf/(e(N)-1))
    predict eps, residuals
    quietly summarize eps, meanonly
    scalar err=max(abs(r(min)),abs(r(max)))
    scalar overall=0
    local n : word count `post'
    foreach x of local post {
        scalar overall=overall+_b[`x']/`n'
    }
    file write out "`f' sa 0 0 " %24.17g (overall) " " %24.17g (err) _n
    foreach x of local cells {
        file write out "`f' sa " (substr("`x'",2,4)) " " (substr("`x'",7,4)) " " %24.17g (_b[`x']) " " %24.17g (_se[`x']*adj) _n
    }
    if "`f'"=="ragged.csv" continue
    bysort id: gen first=_n==1
    gen influence=0
    scalar overall=0
    foreach g of local groups {
        by id: egen base=max(cond(year==`g'-1,value,.))
        foreach t of local periods {
            if `t'==`g'-1 continue
            by id: egen change=max(cond(year==`t',value,.))
            replace change=change-base
            gen active=cohort==`g'
            quietly regress change active if first & inlist(cohort,0,`g'), vce(robust)
            scalar b=_b[active]
            file write out "`f' cs `g' `t' " %24.17g (b) " " %24.17g (_se[active]*sqrt(e(df_r)/e(N))) _n
            if `t'>=`g' {
                scalar overall=overall+b/`n'
                predict u if e(sample), residuals
                replace influence=influence+cond(active,u,-u) if e(sample)
                drop u
            }
            drop active change
        }
        drop base
    }
    quietly count if first & cohort>0
    scalar groupn=r(N)/2
    foreach g of local groups {
        by id: egen base=max(cond(year==`g'-1,value,.))
        gen postdiff=value-base if year>=`g'
        quietly summarize postdiff if cohort==`g', meanonly
        scalar treated=r(mean)
        scalar times=r(N)/groupn
        quietly summarize postdiff if cohort==0, meanonly
        replace influence=influence+times*(treated-r(mean)-overall) if cohort==`g'
        drop base postdiff
    }
    gen variance=(influence/(groupn*`n'))^2
    quietly summarize variance if first, meanonly
    file write out "`f' cs 0 0 " %24.17g (overall) " " %24.17g (sqrt(r(sum))) _n
}
file close out
