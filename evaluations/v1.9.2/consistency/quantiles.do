version 18
set more off
set varabbrev off
mata:
void jointqr(i,X,G,q,prevA,prevV,prevB)
{
    b = st_matrix("B")'
    b = b[rows(b)] \ b[1..(rows(b)-1)]
    u = st_data(.,"y")-X*b
    n = rows(u)
    s = sort(u,1)
    p = 1:+(n-1)*(.25,.75)'
    l = floor(p)
    h = s[l] :+ (s[l:+1]-s[l]) :* (p-l)
    bw = .9*min((sqrt(variance(u)), (h[2]-h[1])/(2*invnormal(.75))))*n^(-.2)
    A = invsym(quadcross(X, normalden(u:/bw):/bw, X))
    v = q[i]*(1-q[i])*A*G*A
    if (i > 1) {
        c = q[i-1]*(1-q[i])*diagonal(prevA*G*A)
        se = sqrt(diagonal(v+prevV)-2*c)
        st_matrix("results",(prevB,b,c,se,2*normal(-abs((b-prevB):/se))))
    }
    prevB = b
    prevA = A
    prevV = v
}
end
file open o using "stata.txt", write text
foreach name in binary continuous {
    import delimited using "`name'.csv", asdouble varnames(1) clear
    ds y, not
    local regressors `r(varlist)'
    generate double constant = 1
    mata: X=st_data(., "constant `regressors'")
    mata: G=quadcross(X,X)
    mata: prevA=prevV=prevB=0
    mata: q=(.25,.50,.51,.75)
    local i = 0
    foreach level in 25 50 51 75 {
        local ++i
        quietly qreg y `regressors', quantile(`level')
        matrix B = e(b)
        mata: jointqr(`i',X,G,q,prevA,prevV,prevB)
        if `i' > 1 {
            forvalues k=1/`=rowsof(results)' {
                file write o "`name' `=`i'-1' `k'"
                forvalues col=1/5 {
                    file write o " " %24.17g (results[`k',`col'])
                }
                file write o _n
            }
        }
    }
}
file close o
