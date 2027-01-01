version 18
set more off
set varabbrev off
file open o using "stata.txt", write text
foreach k in scale1 scale100000000000000 scale1e+16 x10000 x100000000 x1000000000000 x36028797018963968 y1000000000000 {
    local folder = cond(fileexists("../exports/`k'/scale.csv"),"exports","extra-exports")
    import delimited using "../`folder'/`k'/scale.csv", asdouble varnames(1) stringcols(1) clear
    scalar x0=cond(substr("`k'",1,1)=="x",real(substr("`k'",2,.)),0)
    scalar y0=cond(substr("`k'",1,1)=="y",real(substr("`k'",2,.)),0)
    scalar s=cond(substr("`k'",1,5)=="scale",real(substr("`k'",6,.)),1)
    generate double u=(real(x)-x0)/s
    if (x0>2^53) {
        assert substr(x,1,10)==substr("`k'",2,10)
        replace u=real(substr(x,11,.))-real(substr("`k'",12,.))
    }
    assert u==_n
    generate double v=y-y0
    quietly regress v u, vce(hc3)
    matrix M=(1/s,0 \ -x0/s,1)
    matrix V=M*e(V)*M'
    file write o "`k' " %24.17g (_b[_cons]+y0-x0/s*_b[u]) " " %24.17g (_b[u]/s) " " %24.17g (sqrt(V[2,2])) " " %24.17g (sqrt(V[1,1])) _n
}
file close o
