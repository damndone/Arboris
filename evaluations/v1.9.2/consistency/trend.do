version 18
set more off
file open o using "stata.txt", write text
forvalues rep = 1/2 {
    clear
    quietly set obs `=40*`rep''
    generate double t = mod(_n-1,40)
    generate double y = 2*t+1
    collapse (mean) y, by(t)
    quietly regress y t
    quietly summarize y
    file write o "`rep' " %24.17g (_b[t]) " " %24.17g (r(sd)) " " %24.17g (r(mean)) " " %24.17g (y[_N]-y[1]) _n
}
file close o
