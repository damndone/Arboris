version 18
set more off
file open out using "stata.txt", write text
forvalues k=0/11 {
    import delimited using "sample`k'.csv", encoding(utf8) varnames(1) stringcols(2) clear
    drop if x==""
    generate str24 digits=regexr(x,"([.]0|e0)$","")
    generate str24 leading=substr(digits,1,max(0,strlen(digits)-6))
    assert leading==leading[1]
    generate double low=real(substr(digits,-min(strlen(digits),6),.))*cond(substr(digits,1,1)=="-",-1,1)
    egen tag=tag(digits)
    quietly count if tag
    local distinct=r(N)
    quietly summarize low
    file write out "`k' " %6.0f (r(N)) " `distinct' " %24.17g (r(mean)-low[1]) " " %24.17g (r(sd)) _n
}
file close out
