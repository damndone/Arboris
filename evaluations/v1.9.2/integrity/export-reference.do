version 18
set more off
set varabbrev off
set type double
file open o using "stata.txt", write text
program define emit
    args label variable
    file write o "`label'"
    forvalues i=1/`=_N' {
        file write o " " (cond(missing(`variable'[`i']), ".", `variable'[`i']))
    }
    file write o _n
end
tempfile second
import delimited using "right.csv", varnames(1) stringcols(_all) clear
save "`second'"
import delimited using "left.csv", varnames(1) stringcols(_all) clear
preserve
merge 1:1 k using "`second'", keep(master match) nogen
sort k
emit join_a a
emit join_b b
restore
append using "`second'"
emit append_a a
emit append_b b
import delimited using "matches.csv", varnames(1) stringcols(_all) clear
save "`second'", replace
import delimited using "keys.csv", varnames(1) stringcols(_all) clear
merge 1:1 k using "`second'", keep(match) nogen
sort k
emit inner_k k
emit inner_b b
import delimited using "long.csv", varnames(1) stringcols(_all) clear
reshape wide a, i(k) j(period) string
sort k
emit pivot_y ay
import delimited using "pair.csv", varnames(1) stringcols(_all) clear
rename (a b) (n1 n2)
reshape long n, i(k) j(period)
sort period k
emit melt_n n
import delimited using "series.csv", varnames(1) stringcols(_all) clear
generate str24 prior = number[_n-1]
emit lag prior
generate double major = real(substr(number, 1, strlen(number)-6))
generate double minor = real(substr(number, -6, 6))
generate double diff = (major[_n-1]-major[_n-2])*1000000 + minor[_n-1]-minor[_n-2]
generate str24 delta = strtrim(string(diff, "%21.0f")) if !missing(diff)
emit delta delta
file write o "complete" _n
file close o
exit, clear
