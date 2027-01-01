version 17
clear
set more off
import delimited using "recode.csv", varnames(1) stringcols(_all) clear
destring x, generate(base)
recode base (3=8), generate(mixed)
recode base (-4/3=1) (3/7=2) (nonmissing=3), generate(bucket)
generate str20 range = cond(bucket==1, "007", cond(bucket==2, "other", x))
recode base (missing=4) (nonmissing=8), generate(unused)
recode base (3/7=.) (missing=5), generate(blanks)
generate byte truth = (flag == "True") if !missing(flag)
generate str5 words = cond(missing(truth), "", cond(truth, "True", "False"))
generate str5 labeled = cond(truth==1, "1", words)
generate str5 displayed = cond(lower(flag)=="true", "1", flag)
generate str5 upper = cond(upper(flag)=="FALSE", "0", flag)
recode truth (missing=2), generate(logic)
local big "9007199254740993"
local top "18446744073709551615"
generate str20 wide = cond(token == "A", "`big'", token)
generate str20 labels = cond(token == "A", "`big'", "-2") if !missing(token)
generate str20 unsigned = cond(positive == "A", "`top'", subinstr(positive, "+", "", 1))
generate str20 codes = cond(code == "A", "`big'", code)
foreach name in tick negative {
    generate str20 magnitude = subinstr(`name',"-","",1)
    generate double leading = real(substr(magnitude, 1, strlen(magnitude)-8))
    generate double lower = real(substr(magnitude, -8, .))
    generate byte `name'_inside = (leading<90071992 | (leading==90071992 & lower<=54740992)) if !missing(`name')
    drop magnitude leading lower
}
generate byte leftlimit = 2 - tick_inside
generate byte rightlimit = 2 - negative_inside
generate str20 split = cond(missing(maximum), "empty", cond(maximum=="`top'", "top", maximum))
generate str20 high = cond(maximum=="4", "8", maximum)
generate str20 entered = cond(positive=="A", "`top'", strtrim(string(real(positive),"%21.0f"))) if !missing(positive)
generate str20 wholecopy = cond(strlen(compound)>15, compound, strtrim(string(real(compound),"%21.0f"))) if !missing(compound)
generate str20 truthcopy = cond(inlist(lower(logical),"true","false"), strproper(logical), logical)
file open o using "stata.txt", write text
foreach name of varlist mixed range unused blanks words labeled displayed upper logic wide labels unsigned codes leftlimit rightlimit split high entered wholecopy truthcopy {
    file write o "`name'"
    local kind : type `name'
    forvalues i=1/`=_N' {
        if missing(`name'[`i']) file write o " _"
        else if substr("`kind'",1,3) == "str" file write o " " (`name'[`i'])
        else file write o " " %12.0f (`name'[`i'])
    }
    file write o _n
}
assert strtrim(string(real("`big'"),"%21.0f")) != "`big'"
file write o "fraction refuse" _n
count if substr(token,1,1) == "-"
assert r(N) > 0 & strlen("`top'") > 19
file write o "sign refuse" _n
count if !missing(base) & !inrange(base,-4,7)
assert r(N) > 0
file write o "coverage refuse" _n
file write o "complete" _n
file close o
exit, clear
