version 18
set more off
set type double
set obs 48
generate id=_n-1
generate duration=mod(id,8)+2
generate event=mod(floor(id/8)+mod(id,8),4)!=0
generate x=(mod(id,5)-2)/3+(id>=24)
generate group=mod(id,5)<2
file open o using "stata.txt", write text
foreach delta in 0 -.2 .2 -10 {
    generate entry=cond(id<24 | `delta'==-10,0,duration-1+`delta')
    quietly count if entry<2 & duration>=2
    local n=r(N)
    quietly stset duration, failure(event==1) enter(time entry) id(id)
    quietly sts test group, logrank
    local chi=r(chi2)
    foreach rule in efron breslow {
        quietly stcox x, `rule' nolog nohr
        file write o "`delta' `rule' " %24.17g (_b[x]) " " %24.17g (exp(_b[x])) " " %24.17g (_se[x]) " " %24.17g (2*normal(-abs(_b[x]/_se[x]))) " `n' " %24.17g (`chi') _n
    }
    drop entry
}
file close o
