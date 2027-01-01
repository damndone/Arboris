version 18
set more off
set varabbrev off
file open out using "stata.txt", write text
clear
quietly set obs 131073
generate double h = (_n-1)*64/(_N-1)
generate double weight = cond(_n==1|_n==_N,1,cond(mod(_n,2)==0,4,2))
foreach q in 1 2 3 7 64 300 {
    scalar b = `q'/2
    foreach x in 1444 1600 10000 {
        scalar y = `x'/2
        generate double f = weight*exp(-h+(b-1)*ln1p(h/y))
        quietly summarize f, meanonly
        scalar lp = (b-1)*ln(y)-y-lngamma(b)+ln(r(sum)*64/((_N-1)*3))
        file write out "chi2 `q' `x' " %24.17g (lp) _n
        drop f
    }
    foreach d in 100 500 8000 {
        scalar a = `d'/2
        scalar x = 1000000
        scalar lx = -ln1p(`q'*x/`d')
        generate double f = weight*exp(-h+(b-1)*ln1p(-exp(lx-h/a)))
        quietly summarize f, meanonly
        scalar lp = a*lx-ln(a)+lngamma(a+b)-lngamma(a)-lngamma(b)+ln(r(sum)*64/((_N-1)*3))
        file write out "F `q' `d' 1000000 " %24.17g (lp) _n
        drop f
    }
}
file close out
