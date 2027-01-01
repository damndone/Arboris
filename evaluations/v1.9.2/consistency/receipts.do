version 18
set more off
set varabbrev off
import delimited using "inputs.csv", clear varnames(1) asdouble
file open checks using "stata.txt", write text
quietly levelsof caseid, local(ids)
foreach i of local ids {
    forvalues g=0/1 {
        quietly summarize amount if caseid==`i' & site==`g'
        scalar m`g'=r(mean)
        scalar v`g'=r(Var)
    }
    file write checks "`i' " %26.17e (m0) " " %26.17e (m1) " " %26.17e (m1-m0) " "
    capture quietly ttest amount if caseid==`i', by(site) unequal
    if v0==0 & v1==0 {
        assert _rc!=0 | missing(r(t))
        file write checks "unavailable" _n
    }
    else {
        scalar ts=r(t)
        scalar prob=min(1,2*ttail(r(df_t), abs(r(t))))
        scalar df=r(df_t)
        assert !missing(ts,prob,df)
        mata: z=0::16384
        mata: weights=(2:+2:*mod(z,2)):-((z:==0):|(z:==16384))
        mata: theta=z:*(pi()/(2*16384))
        mata: v=-st_numscalar("df")/2*ln1p((st_numscalar("ts")^2/st_numscalar("df")):/cos(theta):^2)
        mata: st_numscalar("lp",max(v)+ln(quadcross(weights,exp(v:-max(v)))/49152))
        file write checks %26.17e (ts) " " %26.17e (df) " " %26.17e (prob) " " %26.17e (lp) _n
    }
}
file close checks
exit, clear
