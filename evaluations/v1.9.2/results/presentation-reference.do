version 18
set more off
set varabbrev off
set type double
file open o using "results.txt", write text
local precise "iterate(150) tolerance(1e-13) ltolerance(1e-14) nrtolerance(1e-14)"
import delimited using "../../../../tests/fixtures/ordered_cut_points/ordered.csv", varnames(1) asdouble clear
foreach link in probit logit {
    quietly o`link' three x z, `precise'
    predict double p1 p2 p3, pr
    foreach j of numlist 1/3 {
        file write o "`link'-`j'"
        forvalues i = 1/`=_N' {
            file write o " " %24.17g (p`j'[`i'])
        }
        file write o _n
    }
    drop p1 p2 p3
}
import delimited using "../../inputs/flags.csv", varnames(1) asdouble clear
quietly probit yes binary, `precise'
predict double phat, pr
quietly logit yes u, `precise'
predict double odds, pr
quietly glm visits tiny, family(poisson) link(log) `precise'
predict double mu, mu
quietly poisson visits small, exposure(exposure) `precise'
predict double total, n
local probit phat
local logit odds
local log mu
local rate total
foreach name in probit logit log rate {
    file write o "`name'"
    forvalues i = 1/`=_N' {
        file write o " " %24.17g (``name''[`i'])
    }
    file write o _n
}
import delimited using "../../inputs/exact.csv", varnames(1) asdouble clear
quietly poisson visits z, `precise'
file write o "reduced " %24.17g (_b[_cons]) " " %24.17g (_b[z]) _n
import delimited using "../../inputs/event.csv", varnames(1) asdouble clear
scalar panel_rows = _N
quietly reshape wide amount x, i(firm) j(period)
foreach method in simple interaction {
    file write o "`method'-size " %24.17g (_N) " " %24.17g (panel_rows) _n
}
quietly levelsof first if first > 0, local(groups)
scalar size=0
scalar sat=0
scalar dr=0
matrix cells=J(1,1,.)
file write o "dr-cells"
foreach g of local groups {
    local b = `g'-1
    generate byte treated = first==`g' if inlist(first,0,`g')
    quietly logit treated x`b', `precise'
    predict double index, xb
    generate double odds = exp(index)
    assert invlogit(index)<.995 if treated==0
    forvalues t = `g'/8 {
        generate double diff=amount`t'-amount`b'
        quietly regress diff treated
        scalar unadjusted=_b[treated]
        matrix cells=cells,unadjusted
        quietly regress diff x`b' if treated==0
        predict double residual, residuals
        quietly summarize residual if treated==1, meanonly
        scalar n=r(N)
        scalar avg=r(mean)
        quietly summarize residual [aw=odds] if treated==0, meanonly
        scalar att=avg-r(mean)
        scalar dr=dr+n*att
        scalar sat=sat+n*unadjusted
        scalar size=size+n
        file write o " " %24.17g (att)
        drop diff residual
    }
    drop index odds treated
}
file write o _n "saturated-cells"
forvalues j=2/`=colsof(cells)' {
    file write o " " %24.17g (cells[1,`j'])
}
file write o _n "dr " %24.17g (dr/size) _n "saturated " %24.17g (sat/size) _n
import delimited using "../../../../tests/fixtures/dcdh/panel_nonabsorbing.csv", varnames(1) asdouble clear
bysort id (year): assert d[1]==0 & _N==8
bysort id: egen first = min(cond(d==1,year,.))
scalar panel_rows = _N
quietly reshape wide y d, i(id) j(year)
file write o "switching-size " %24.17g (_N) " " %24.17g (panel_rows) _n
quietly levelsof first if first<=6, local(groups)
file write o "switching"
scalar sum=0
scalar size=0
forvalues h = 0/2 {
    scalar effect=0
    scalar weight=0
    foreach g of local groups {
        local b = `g'-1
        local t = `g'+`h'
        generate double diff=y`t'-y`b'
        generate byte switcher = first==`g' if first==`g' | first>`t'
        quietly regress diff switcher
        quietly count if switcher==1
        scalar effect=effect+r(N)*_b[switcher]
        scalar weight=weight+r(N)
        drop diff switcher
    }
    scalar sum=sum+effect
    scalar size=size+weight
    file write o " " %24.17g (effect/weight)
}
file write o " " %24.17g (sum/size) _n "complete" _n
file close o
exit, clear
