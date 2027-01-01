version 18
set more off
set varabbrev off
file open out using "stata.txt", write text
use "visits.dta", clear
foreach hour in 00 05 {
    quietly regress y x if at==clock("2020-01-02 `hour':00:00", "YMDhms"), vce(robust)
    assert rowid==_n-1 if e(sample)
    quietly summarize rowid if e(sample), meanonly
    scalar ids=r(sum)
    quietly summarize detail if e(sample), meanonly
    file write out "`hour' " (e(N)) " " (ids) " " (r(sum)) " " %24.17g (_b[x]) " " %24.17g (_se[x]) _n
}
foreach zone in Shanghai New_York {
    import delimited using "`zone'.csv", varnames(1) asdouble clear
    generate double ms=clock(substr(at,1,19),"YMDhms")-real(substr(at,-6,3))*3600000
    replace ms=ms+real(substr(at,20,7))*1000 if substr(at,20,1)=="."
    assert _N==60 & rowid==_n-1 & ms-ms[1]==rowid*3600000+(rowid>=30)
    quietly regress y x if !missing(ms), vce(robust)
    quietly summarize rowid if e(sample), meanonly
    scalar ids=r(sum)
    quietly summarize detail if e(sample), meanonly
    file write out "`zone' " (e(N)) " " (ids) " " (r(sum)) " " %24.17g (_b[x]) " " %24.17g (_se[x]) _n
}
file close out
