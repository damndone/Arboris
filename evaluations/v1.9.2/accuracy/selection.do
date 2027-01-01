version 18
set more off
set varabbrev off
file open out using "stata.txt", write text
import delimited using "categories.csv", varnames(1) stringcols(2) asdouble clear
encode code, gen(group)
foreach v in 007 7 {
    quietly regress y x i.group if code!="`v'", vce(robust)
    quietly summarize idx if e(sample), meanonly
    file write out "`v' " (e(N)) " " (r(sum)) " " %24.17g (_b[x]) " " %24.17g (_se[x]) _n
}
import delimited using "identifiers.csv", varnames(1) stringcols(2) asdouble clear
levelsof parcel, local(ids) clean
foreach v of local ids {
    quietly regress y x if parcel=="`v'", vce(robust)
    quietly summarize idx if e(sample), meanonly
    file write out "`v' " (e(N)) " " (r(sum)) " " %24.17g (_b[x]) " " %24.17g (_se[x]) _n
}
file close out
exit, clear
