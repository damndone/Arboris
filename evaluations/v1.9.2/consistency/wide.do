version 18
clear all
set more off
mata:
real scalar skew_centered(real matrix digits, real scalar variance)
{
    real scalar n, i, j, t, c, s
    real rowvector terms
    n = rows(digits)
    digits = digits*n :- colsum(digits)
    terms = J(1, 28, 0)
    for (i=1; i<=10; i++)
        for (j=1; j<=10; j++)
            terms[|1,i+j-1 \ 1,i+j+8|] = terms[|1,i+j-1 \ 1,i+j+8|] + cross(digits[,i]:*digits[,j],digits)
    for (t=1; t<28; t++) {
        c = round(terms[t]/100)
        terms[t] = terms[t]-100*c
        terms[t+1] = terms[t+1]+c
    }
    s = 0
    for (t=28; t>=1; t--) s = 100*s + terms[t]
    c = variance*(n-1)/n
    return(s/(n*n*n*n)/(c*sqrt(c)))
}
end
file open out using "stata.txt", write text
forvalues k = 0/7 {
    import delimited "sample`k'.csv", clear stringcols(1)
    generate double signx = cond(substr(x,1,1)=="-",-1,1)
    generate str20 absolute = substr("00000000000000000000"+subinstr(x,"-","",1),-20,20)
    generate double upper = signx * real(substr(absolute,1,10))
    generate double lower = signx * real(substr(absolute,11,10))
    sort upper lower
    generate double position = _n
    forvalues i = 1/10 {
        generate double part`i' = signx*real(substr(absolute,21-2*`i',2))
    }
    generate double value = upper*1e10 + lower
    quietly summarize value, detail
    scalar variance = r(Var)
    scalar kurt = r(kurtosis)
    mata: st_numscalar("skew",skew_centered(st_data(.,"part1-part10"),st_numscalar("variance")))
    quietly summarize upper, meanonly
    scalar top = r(sum)
    quietly summarize lower, meanonly
    file write out "`k' " %20.0f (top) " " %20.0f (r(sum)) " " %24.17g (variance) " " %24.17g (skew) " " %24.17g (kurt)
    foreach p in 1 5 10 25 50 75 90 95 99 {
        quietly _pctile position, p(`p')
        local lo = floor(r(r1))
        local hi = ceil(r(r1))
        file write out " " %20.0f (upper[`lo']+upper[`hi']) " " %20.0f (lower[`lo']+lower[`hi'])
    }
    file write out _n
}
file close out
