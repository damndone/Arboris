version 18
set more off
set varabbrev off
set type double
local precise "iterate(150) tolerance(1e-13) ltolerance(1e-14) nrtolerance(1e-14)"
file open out using "results.txt", write text
import delimited using "../../inputs/units.csv", varnames(1) asdouble clear
foreach kind in all distinct {
  preserve
  if "`kind'" == "distinct" {
    duplicates drop
  }
  quietly poisson visits small, `precise'
  scalar b = _b[small]
  quietly probit yes u, `precise'
  file write out "`kind' " (e(N)) " " %24.16g (b) " " %24.16g (_b[u]) _n
  restore
}
quietly poisson visits small, exposure(exposure) `precise'
quietly margins, dydx(small) predict(ir)
matrix rate = r(b)
quietly margins, dydx(small) predict(n)
matrix count = r(b)
file write out "effects " %24.16g (rate[1,1]) " " %24.16g (count[1,1]) _n
import delimited using "../../inputs/clusters.csv", varnames(1) asdouble clear
foreach kind in hc1 cluster normal {
  if "`kind'" == "hc1" {
    quietly regress amount x, vce(robust)
  }
  else {
    quietly regress amount x, vce(cluster firm)
  }
  scalar b = _b[x]
  scalar se = _se[x]
  scalar p = cond("`kind'" == "normal",2*normal(-abs(b/se)),2*ttail(e(df_r),abs(b/se)))
  scalar width = se * cond("`kind'" == "normal",invnormal(.975),invttail(e(df_r),.025))
  file write out "`kind' " %24.16g (b) " " %24.16g (se) " " %24.16g (p) " " %24.16g (b-width) " " %24.16g (b+width) _n
}
import delimited using "../../inputs/flags.csv", varnames(1) asdouble clear
foreach kind in probit indicator logit count rate {
  local x = cond("`kind'"=="indicator","binary","u")
  local options ""
  if inlist("`kind'","probit","indicator") {
    quietly probit yes `x', `precise'
  }
  if "`kind'"=="logit" {
    quietly logit yes u, `precise'
  }
  if "`kind'"=="count" {
    quietly poisson visits u, `precise'
  }
  if "`kind'"=="rate" {
    quietly poisson visits u, exposure(exposure) `precise'
    local options "predict(ir)"
  }
  if "`kind'"=="indicator" {
    file write out "change " %24.16g (normal(_b[binary]+_b[_cons])-normal(_b[_cons])) _n
  }
  quietly margins, dydx(`x') `options'
  matrix m = r(table)
  file write out "derivative-`kind' " %24.16g (m[1,1]) " " %24.16g (m[2,1]) " " %24.16g (m[5,1]) " " %24.16g (m[6,1]) " " %24.16g (m[4,1]) _n
}
file write out "complete" _n
file close out
exit, clear
