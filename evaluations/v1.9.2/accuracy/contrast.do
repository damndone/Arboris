version 18
set more off
set varabbrev off
set type double
program define offsetvalues
    args source base target
    tempvar s b a c
    gen `s'=cond(substr(`source',1,1)=="-",-1,1)
    gen `b'=cond(substr(`base',1,1)=="-",-1,1)
    gen `a'="0000000"+subinstr(`source',"-","",1)
    gen `c'="0000000"+subinstr(`base',"-","",1)
    gen `target'=(`s'*real(substr(`a',1,strlen(`a')-6))-`b'*real(substr(`c',1,strlen(`c')-6)))*1e6+`s'*real(substr(`a',-6,.))-`b'*real(substr(`c',-6,.))
end
file open o using "stata.txt", write text
local files : dir "." files "linear*.csv"
foreach f of local files {
    import delimited using "`f'", varnames(1) stringcols(_all) clear
    offsetvalues y y0 value
    offsetvalues x x0 pred
    gen z=pred+mod(_n-1,5)
    gen w=mod(_n-1,4)+1
    gen unit=mod(_n-1,12)
    gen two=floor((_n-1)/42)
    gen four=floor((_n-1)/21)
    quietly regress value pred, vce(hc3)
    file write o "`f' " %24.17g (_b[pred]) " " %24.17g (_se[pred]) " " %24.17g (e(r2))
    quietly correlate value pred
    file write o " " %24.17g (r(rho))
    quietly ttest value, by(two) unequal
    file write o " " %24.17g (r(t))
    quietly regress value i.four
    file write o " " %24.17g (e(F))
    svyset unit [pw=w]
    quietly svy: regress value pred
    file write o " " %24.17g (_b[pred]) " " %24.17g (_se[pred])
    quietly ivregress 2sls value (pred=z), vce(robust)
    file write o " " %24.17g (_b[pred]) " " %24.17g (_se[pred]) _n
}
local files : dir "." files "event*.csv"
foreach f of local files {
    import delimited using "`f'", varnames(1) stringcols(_all) clear
    offsetvalues y y0 value
    destring year cohort id d, replace
    gen ever=cohort>0
    quietly regress value d i.year i.id
    file write o "`f' " %24.17g (_b[d]) " " %24.17g (_se[d])
    xtset id year
    quietly xtreg value d i.year, fe vce(cluster id)
    file write o " " %24.17g (_b[d]) " " %24.17g (_se[d])
    bysort id: egen ref=mean(cond(year==2003,value,.))
    gen change=value-ref
    forvalues yr=2004/2008 {
        quietly regress change ever if year==`yr'
        file write o " " %24.17g (_b[ever])
    }
    forvalues yr=2000/2008 {
        if `yr'!=2003 gen wave`yr'=ever*(year==`yr')
    }
    quietly xtreg value i.year wave*, fe
    forvalues yr=2004/2008 {
        file write o " " %24.17g (_b[wave`yr'])
    }
    file write o _n
}
import delimited using "lineary6.csv", varnames(1) stringcols(_all) clear
offsetvalues y y0 value
offsetvalues x x0 pred
quietly ttest value==1
file write o "tests " %24.17g (r(t))
quietly ttest value==pred
file write o " " %24.17g (r(t))
keep if value!=pred
generate absdiff=abs(value-pred)
egen ranks=rank(absdiff)
quietly summarize ranks if value<pred, meanonly
file write o " " %24.17g (min(r(sum),_N*(_N+1)/2-r(sum)))
quietly signrank value=pred
file write o " " %24.17g (2*normal(-abs(r(z)))) _n
file close o
import delimited using "crossing.csv", varnames(1) stringcols(4) clear
generate origin=cond(id<10,cond(year<2003,"-5000000000000000000","5000000000000000000"),"0")
offsetvalues y origin change
drop y
mkdir split
gen y=change/1e4
export delimited id year d y using "split/noise.csv"
replace y=y+real(origin)/1e18
export delimited id year d y using "split/jump.csv"
