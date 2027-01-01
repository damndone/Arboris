version 18
set more off
set varabbrev off
local precise "iterate(150) tolerance(1e-13) ltolerance(1e-14) nrtolerance(1e-14)"
set type double
file open o using "results.txt", write text
foreach name in alias exact constant postdrop missing separate vacant control base {
  capture noisily import delimited using "../../inputs/`name'.csv", varnames(1) asdouble clear
  local rc = _rc
  if `rc' {
    file write o "`name' import-error " (`rc') _n
    continue
  }
  if inlist("`name'","missing","separate","vacant") {
    foreach v in yes visits x z exposure {
      capture destring `v', replace
    }
    capture count if !missing(yes, x, z)
    local n = r(N)
    file write o "`name' complete " (`n') _n
    capture noisily probit yes x z
    local rc = _rc
    file write o "`name' probit-rc " (`rc') _n
    continue
  }
  local x "x z"
  if "`name'"=="control" local x "x z w"
  foreach m in logit probit poisson rate {
    capture estimates clear
    if inlist("`m'","logit","probit") {
      capture noisily `m' yes `x', nolog
    }
    if "`m'"=="poisson" {
      capture noisily poisson visits `x', nolog
    }
    if "`m'"=="rate" {
      capture noisily poisson visits `x', exposure(exposure) nolog
    }
    if _rc {
      file write o "`name' `m' failed" _n
      continue
    }
    file write o "`name' `m' " (e(N)) " " (e(rank)) " " %20.14g (_b[x]) " " %20.14g (_se[x]) " " %20.14g (_b[z]) " " %20.14g (_se[z]) " " %20.14g (_b[_cons])
    if "`name'"=="control" file write o " " %20.14g (_b[w]) " " %20.14g (_se[w])
    file write o _n
  }
}
import delimited using "../../inputs/continuous.csv", varnames(1) asdouble clear
foreach cols in "x z" "z twice" "z" {
  quietly regress amount `cols'
  file write o "continuous `cols' " (e(rank)) " " %20.14g (_b[_cons]) " " %20.14g (_b[z]) _n
}
import delimited using "../../inputs/units.csv", varnames(1) asdouble clear
quietly probit yes u, `precise'
file write o "probit " %20.14g (_b[_cons]) " " %20.14g (_b[u]) " " %20.14g (exp(_b[u])) _n
forvalues v=-2/1 {
  scalar p0 = normal(_b[_cons]+_b[u]*`v')
  scalar p1 = normal(_b[_cons]+_b[u]*(`v'+1))
  file write o "probit-step `v' " %20.14g (p0) " " %20.14g (p1) " " %20.14g (p1-p0) " " %20.14g ((p1/(1-p1))/(p0/(1-p0))) _n
}
generate double stepdiff=normal(_b[_cons]+_b[u]*(u+1))-normal(_b[_cons]+_b[u]*u)
generate double deriv=normalden(_b[_cons]+_b[u]*u)*_b[u]
quietly summarize stepdiff, meanonly
scalar stepmean=r(mean)
quietly summarize deriv, meanonly
file write o "probit-average " %20.14g (stepmean) " " %20.14g (r(mean)) _n
quietly logit yes u, `precise'
file write o "logit " %20.14g (_b[u]) " " %20.14g (exp(_b[u])) _n
foreach m in poisson rate negative-binomial negative-slope {
  if "`m'"=="poisson" quietly poisson visits small, `precise'
  if "`m'"=="rate" quietly poisson visits small, exposure(exposure) `precise'
  if "`m'"=="negative-binomial" quietly nbreg visits small, difficult `precise'
  if "`m'"=="negative-slope" quietly poisson rare small, `precise'
  scalar b=_b[small]
  scalar s=_se[small]
  scalar crit=invnormal(.975)
  capture drop mu
  quietly predict double mu, n
  quietly summarize mu, meanonly
  scalar meanmu=r(mean)
  foreach d in 1 100 {
    file write o "`m' units `d' " %20.14g (b) " " %20.14g (s) " " %20.14g (exp(b*`d')) " " %20.14g (exp((b-crit*s)*`d')) " " %20.14g (exp((b+crit*s)*`d')) " " %20.14g (meanmu*(exp(b*`d')-1)) _n
  }
}
import delimited using "../../inputs/clusters.csv", varnames(1) asdouble clear
quietly regress amount x, vce(cluster firm)
file write o "cluster " (e(N_clust)) " " %20.14g (_b[x]) " " %20.14g (_se[x]) " " %20.14g (_b[x]-invttail(e(df_r),.025)*_se[x]) " " %20.14g (_b[x]+invttail(e(df_r),.025)*_se[x]) _n
quietly regress amount x
file write o "unadjusted " %20.14g (_b[x]) " " %20.14g (_se[x]) " " %20.14g (_b[x]-invttail(e(df_r),.025)*_se[x]) " " %20.14g (_b[x]+invttail(e(df_r),.025)*_se[x]) _n
import delimited using "../../inputs/survey.csv", varnames(1) asdouble clear
egen unit = group(psu)
egen layer = group(stratum)
quietly svyset unit [pw=weight], strata(layer)
quietly svy: regress y x1 x2
file write o "survey-ols " (e(df_r)) " " %20.14g (_b[x1]) " " %20.14g (_se[x1]) " " %20.14g (_b[x1]-invttail(e(df_r),.025)*_se[x1]) " " %20.14g (_b[x1]+invttail(e(df_r),.025)*_se[x1]) _n
import delimited using "../../inputs/event.csv", varnames(1) asdouble clear
quietly xtset firm period
local cols ""
forvalues i=0/11 {
 if `i'!=5 {
   generate double k`i'=first>0 & period-first==`i'-6
   local cols "`cols' k`i'"
 }
}
quietly xtreg amount `cols' i.period, fe vce(cluster firm)
forvalues i=0/11 {
 if `i'!=5 {
   scalar a=_b[k`i']
   scalar s=_se[k`i']
   scalar half=invttail(e(df_r),.025)*s
   file write o "event " (`i'-6) " " %20.14g (scalar(a)) " " %20.14g (scalar(s)) " " %20.14g (scalar(a)-scalar(half)) " " %20.14g (scalar(a)+scalar(half)) _n
 }
}
import delimited using "../../inputs/flags.csv", varnames(1) asdouble clear
quietly probit yes binary, iterate(150) tolerance(1e-13) ltolerance(1e-14) nrtolerance(1e-14)
scalar a=normal(_b[_cons])
scalar b=normal(_b[_cons]+_b[binary])
file write o "binary-probit " %20.14g (a) " " %20.14g (b) " " %20.14g (b-a) " " %20.14g (_b[binary]) " " %20.14g (exp(_b[binary])) " " %20.14g (b/(1-b)/(a/(1-a))) _n
foreach n in units_id units {
 import delimited using "../../inputs/`n'.csv", varnames(1) asdouble clear
 if "`n'"=="units" quietly duplicates drop
 quietly probit yes u
 scalar a=_b[u]
 quietly poisson visits small
 file write o "size " (e(N)) " " %20.14g (a) " " %20.14g (_b[small]) " " %20.14g (exp(_b[small]*100)) _n
}
import delimited using "../../inputs/onelevel.csv", varnames(1) asdouble clear
generate west=(sector=="west")
quietly poisson visits west x, exposure(exposure)
file write o "onelevel " (e(N)) " " (e(rank)) " " (_b[west]) " " (_se[west]) " " %20.14g (_b[x]) _n
import delimited using "../../inputs/survey.csv", varnames(1) asdouble clear
egen unit=group(psu)
egen layer=group(stratum)
quietly svyset unit [pweight=weight], strata(layer)
foreach m in logit probit poisson {
 local y="visits"
 if "`m'"!="poisson" local y="chosen"
 quietly `m' `y' x1 x2
 scalar a=_b[x1]
 quietly svy: `m' `y' x1 x2
 scalar b=_b[x1]
 quietly predict double eta`m', xb
 if "`m'"=="probit" generate double del`m'=normal(eta`m'+b)-normal(eta`m')
 if "`m'"=="poisson" generate double del`m'=exp(eta`m'+b)-exp(eta`m')
 if "`m'"=="logit" generate double del`m'=invlogit(eta`m'+b)-invlogit(eta`m')
 quietly summarize del`m' [aw=weight], meanonly
 file write o "survey `m' " %20.14g (a) " " %20.14g (b) " " %20.14g (_se[x1]) " " %20.14g (exp(b)) " " %20.14g (r(mean)) _n
}
import delimited using "../../inputs/clusters.csv", varnames(1) asdouble clear
quietly regress amount x, vce(robust)
file write o "robust " %18.13g (_b[x]) " " %18.13g (_se[x]) " " %5.0g (e(df_r)) " " %18.13g (2*ttail(e(df_r),abs(_b[x]/_se[x]))) " " %18.13g (2*normal(-abs(_b[x]/_se[x]))) _n
quietly regress amount x, vce(hc2)
file write o "hc2 " %18.13g (_b[x]) " " %18.13g (_se[x]) " " %5.0g (e(df_r)) " " %18.13g (2*ttail(e(df_r),abs(_b[x]/_se[x]))) " " %18.13g (2*normal(-abs(_b[x]/_se[x]))) _n
quietly regress amount x, vce(hc3)
file write o "hc3 " %18.13g (_b[x]) " " %18.13g (_se[x]) " " %5.0g (e(df_r)) " " %18.13g (2*ttail(e(df_r),abs(_b[x]/_se[x]))) " " %18.13g (2*normal(-abs(_b[x]/_se[x]))) _n
quietly regress amount x, vce(cluster firm)
file write o "cluster firm " %18.13g (_b[x]) " " %18.13g (_se[x]) " " %5.0g (e(df_r)) " " %18.13g (2*ttail(e(df_r),abs(_b[x]/_se[x]))) " " %18.13g (2*normal(-abs(_b[x]/_se[x]))) _n
import delimited using "../../inputs/units_id.csv", varnames(1) asdouble clear
quietly poisson visits small, nrtolerance(1e-13)
quietly estat ic
matrix Z = r(S)
file write o "criteria poisson " %20.14g (e(ll)) " " %20.14g (Z[1,5]) " " %20.14g (Z[1,6]) _n
quietly glm visits small, family(poisson) link(log) nrtolerance(1e-13)
quietly estat ic
matrix Z = r(S)
file write o "criteria glm " %20.14g (e(ll)) " " %20.14g (Z[1,5]) " " %20.14g (Z[1,6]) _n
quietly poisson visits small, exposure(exposure) nrtolerance(1e-13)
quietly estat ic
matrix Z = r(S)
file write o "criteria rate " %20.14g (e(ll)) " " %20.14g (Z[1,5]) " " %20.14g (Z[1,6]) _n
quietly logit yes u, nrtolerance(1e-13)
quietly estat ic
matrix Z = r(S)
file write o "criteria logit " %20.14g (e(ll)) " " %20.14g (Z[1,5]) " " %20.14g (Z[1,6]) _n
file write o "complete" _n
file close o
exit, clear
