version 18
set more off
set varabbrev off
set type double
file open o using "stata.txt", write text
local files : dir "." files "*.csv"
foreach f of local files {
    import delimited using "`f'", varnames(1) numericcols(_all) asdouble clear
    egen t=group(year)
    bysort id: egen first=min(cond(d==1,t,.))
    bysort id: egen available=total(inrange(t,first-1,first+2) & !missing(y))
    capture confirm variable cl
    if _rc generate cl=id
    keep id first available t y cl
    reshape wide y, i(id) j(t)
    levelsof first if available==4, local(groups)
    local pools
    foreach g of local groups {
        local keep=1
        forvalues h=0/2 {
            quietly count if first>`g'+`h' & !missing(y`=`g'-1',y`=`g'+`h'')
            if r(N)==0 local keep=0
        }
        if `keep' local pools `pools' `g'
    }
    generate cumulative=0
    local overall=0
    foreach ell in -3 -2 0 1 2 {
        local sum=0
        local total=0
        generate influence=0
        foreach g of local pools {
            if `g'+`ell'<1 continue
            local end=`g'+cond(`ell'<0,-`ell'-2,`ell')
            generate change=y`=`g'+`ell''-y`=`g'-1' if !missing(y`end')
            generate sw=first==`g' & available==4
            quietly count if sw & !missing(change)
            local ns=r(N)
            quietly count if first>`end' & !missing(change)
            local nc=r(N)
            if `ns'>0 & `nc'>0 {
                quietly regress change sw if sw | first>`end'
                local sum=`sum'+`ns'*_b[sw]
                local total=`total'+`ns'
                quietly predict double residual if e(sample), residuals
                egen unique=tag(sw cl) if e(sample)
                bysort sw: egen size=total(unique)
                egen pooled=tag(cl) if !missing(residual)
                quietly summarize pooled, meanonly
                local all=r(sum)
                quietly summarize change if !missing(residual), meanonly
                quietly replace residual=change-r(mean) if size==1 & !missing(residual)
                quietly replace size=`all' if size==1
                quietly replace influence=influence+(2*sw-1)*residual*`ns'/cond(sw,`ns',`nc')*sqrt(size/(size-1)) if !missing(residual) & size>1
                drop residual size unique pooled
            }
            drop change sw
        }
        if `ell'>=0 {
            local overall=`overall'+`sum'/`total'/3
            quietly replace cumulative=cumulative+influence/`total'/3
        }
        bysort cl: egen grouped=total(influence)
        bysort cl: replace influence=cond(_n==1,(grouped/`total')^2,0)
        drop grouped
        quietly summarize influence, meanonly
        file write o "`f' `ell' " %24.17g (`sum'/`total') " " %24.17g (sqrt(r(sum))) " `total'" _n
        drop influence
    }
    bysort cl: egen pooled=total(cumulative)
    bysort cl: replace cumulative=cond(_n==1,pooled^2,0)
    quietly summarize cumulative, meanonly
    file write o "`f' overall " %24.17g (`overall') " " %24.17g (sqrt(r(sum))) " `total'" _n
}
file close o
