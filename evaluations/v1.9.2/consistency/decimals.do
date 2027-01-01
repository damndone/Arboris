version 18
set more off
set varabbrev off
file open o using "stata.txt", write text
foreach key in plain dot scientific e0 mix {
    import delimited using "../inputs/9007199254740992-`key'/sample.csv", asdouble varnames(1) stringcols(2) clear
    generate str20 text = regexr(x,"([.]0|e0)$","")
    replace text = subinstr(regexr(text,"e15$",""),".","",.) if regexm(text,"e15$")
    assert strlen(text)==16 & substr(text,1,12)==substr(text[1],1,12)
    generate double k = real(substr(text,13,4))
    quietly summarize k
    replace k = k - r(min)
    quietly regress y k
    quietly lincom k
    file write o "`key' " %8.0f (_N) " " %24.17g (r(estimate)) " " %24.17g (r(se)) " " %24.17g (r(p))
    quietly summarize k, detail
    local med=r(p50)
    local lower=r(p25)
    file write o " " %24.17g (r(sd))
    quietly correlate k y
    file write o " " %24.17g (r(rho))
    quietly count if k==0
    file write o " " %8.0f (r(N))
    quietly count if k>=`med'
    file write o " " %8.0f (r(N))
    quietly count if k<=`lower'
    file write o " " %8.0f (r(N)) _n
}
foreach key in scale1 x1000000000000 {
    import delimited using "../exports/`key'/scale.csv", asdouble varnames(1) clear
    quietly summarize x
    scalar origin = r(min)
    generate double k = x-origin
    quietly regress y k
    file write o "`key' " %24.17g (_b[k]) " " %24.17g (_b[_cons]-_b[k]*origin) _n
}
foreach j in 36 38 40 {
    import delimited using "../extremes/`j'/sample.csv", asdouble varnames(1) clear
    quietly ivregress 2sls y x1 (xe=z), vce(robust)
    scalar zz=_b[x1]/_se[x1]
    file write o "z`j' " %24.17g (_b[x1]) " " %24.17g (_se[x1]) " " %24.17g (zz) " " %24.17g (ln(2)+lnnormal(-abs(zz))) _n
}
file close o
