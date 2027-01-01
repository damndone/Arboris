version 18
set more off
set varabbrev off
file open out using "stata.txt", write text
foreach step in 1 2 {
    clear
    scalar unit = cond(`step'==1, 1e16, 2^58)
    quietly set obs 60
    generate double x = _n - cond(`step'==1, 0, 30)
    generate double y = 5 + 2*_n + (mod(_n-1,3)-1)*.3
    quietly regress y x, vce(hc3)
    matrix M = (0,1 \ 1/unit,0)
    matrix V = M*e(V)*M'
    file write out %24.17g (unit) " " %24.17g (_b[_cons]) " " %24.17g (_b[x]/unit)
    file write out " " %24.17g (sqrt(V[1,1])) " " %24.17g (sqrt(V[2,2]))
    file write out " " %24.17g (V[1,1]) " " %24.17g (V[1,2]) " " %24.17g (V[2,1]) " " %24.17g (V[2,2]) _n
}
assert 2^60 - 1 == 2^60
file close out
