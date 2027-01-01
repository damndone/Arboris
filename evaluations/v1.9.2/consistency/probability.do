version 18
file open out using "stata.txt", write text
foreach n in 30 60 85 {
    clear
    set obs `n'
    gen x=_n
    gen double y=5+2*x+(mod(x-1,3)-1)*.3
    foreach method in HC1 HC3 {
        local v=cond("`method'"=="HC1","robust","hc3")
        quietly regress y x, vce(`v')
        lincom x
        file write out "`n' `method' " %24.17g (r(t)) " " %24.17g (r(p)) " "
        test x=0
        file write out %24.17g (r(p)) _n
    }
}
file close out
