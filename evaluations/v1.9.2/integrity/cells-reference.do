version 18
set more off
set varabbrev off
set type double
file open out using "stata.txt", write text
foreach case in post pre {
    import delimited using "`case'.csv", varnames(1) asdouble clear
    isid unit year
    quietly levelsof cohort if cohort>0, local(groups)
    quietly levelsof year, local(dates)
    foreach g of local groups {
        quietly generate byte group_ = cohort==`g'
        foreach t of local dates {
            forvalues advance=0/1 {
                forvalues base=0/1 {
                    local ref = `g'-1-`advance'
                    local r = cond(`base'==1 | `t'>`ref',`ref',`t'-1)
                    if `r'==`t' continue
                    quietly count if year==`r'
                    if r(N)==0 continue
                    quietly bysort unit: egen double ref_ = max(cond(year==`r', y, .))
                    quietly generate double dy_ = y-ref_ if year==`t'
                    forvalues later=0/1 {
                        quietly generate byte include_ = !missing(dy_) & (group_ | cohort==0 | (`later' & cohort>max(`r',`t')+`advance'))
                        quietly count if group_ & include_
                        local nt = r(N)
                        quietly count if !group_ & include_
                        local nc = r(N)
                        file write out "`case'_`advance'_`base'_`later'_`g'_`t' `nt' `nc'"
                        if `nt' & `nc' {
                            quietly regress dy_ group_ if include_, vce(robust)
                            file write out " " %24.17g (_b[group_]) " " %24.17g (_se[group_]*sqrt(e(df_r)/e(N)))
                        }
                        file write out _n
                        drop include_
                    }
                    drop ref_ dy_
                }
            }
        }
        drop group_
    }
}
file write out "complete" _n
file close out
exit, clear
