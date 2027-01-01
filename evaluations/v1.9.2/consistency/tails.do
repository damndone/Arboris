version 18
set more off
set varabbrev off
file open out using "stata.txt", write text
foreach n in 48 96 160 1400 {
    clear
    quietly set obs `n'
    generate double time = _n
    generate byte g = _n<=_N/2
    quietly stset time
    quietly sts test g, logrank
    scalar stat = r(chi2)
    file write out "rank `n' " %24.17g (stat) " " %24.17g (ln(2)+lnnormal(-sqrt(stat))) _n
}
clear
quietly set obs 131073
generate double h = (_n-1)*64/(_N-1)
generate double w = cond(_n==1|_n==_N,1,cond(mod(_n,2)==0,4,2))
foreach df in 100 300 999 {
    foreach x in 100 2000 100000 {
        scalar d = `df'
        scalar t = `x'
        scalar base = lngamma((d+1)/2)-lngamma(d/2)-ln(d*_pi)/2-(d+1)*ln(1+t^2/d)/2
        generate double area = w*exp(h/d-(d+1)*ln(1+t^2/(d+t^2)*(exp(2*h/d)-1))/2)
        quietly summarize area, meanonly
        scalar lp = base+ln(2*t/d*r(sum)*64/((_N-1)*3))
        file write out "t `df' `x' " %24.17g (lp) _n
        drop area
    }
}
foreach z in 36 38 38.5 40 {
    file write out "z `z' " %24.17g (ln(2)+lnnormal(-`z')) _n
}
file close out
