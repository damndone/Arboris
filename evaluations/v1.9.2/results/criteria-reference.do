version 18
set more off
set varabbrev off
set type double
file open o using "results.txt", write text
import delimited using "../../inputs/units_id.csv", varnames(1) asdouble clear
local index "probit yes u,"
local fixed "glm visits small, family(nbinomial .5) link(log)"
local joint "nbreg visits small, dispersion(mean)"
local constant "nbreg visits small, dispersion(constant)"
local binary "glm yes u, family(binomial) link(logit)"
foreach model in index fixed joint constant binary {
    quietly ``model'' nrtolerance(1e-13) iterate(200)
    quietly estat ic
    matrix Z = r(S)
    file write o "`model' " %24.17g (e(ll)) " " %24.17g (Z[1,5]) " " %24.17g (Z[1,6]) " " (Z[1,4]) _n
}
generate double prop = .1+.8*yes
generate double partial = .1+.8*visits
quietly fracreg logit prop small exposure, nrtolerance(1e-13)
file write o "quasi binary " %24.17g (_b[small]) " " "`e(chi2type)'" _n
quietly poisson partial small exposure, vce(robust) nrtolerance(1e-13)
file write o "quasi count " %24.17g (_b[small]) " " "`e(chi2type)'" _n
foreach size in 10 100 {
    generate double success`size' = round(prop * `size')
    quietly glm success`size' exposure, family(binomial `size') link(logit) nrtolerance(1e-13)
    scalar restricted = e(ll)
    quietly glm success`size' small exposure, family(binomial `size') link(logit) nrtolerance(1e-13)
    file write o "trials `size' " %24.17g (_b[small]) " " %24.17g (2*(e(ll)-restricted)) _n
}
quietly poisson visits small, exposure(exposure) nrtolerance(1e-13)
scalar restricted = e(ll)
quietly poisson visits small yes, exposure(exposure) nrtolerance(1e-13)
file write o "matched exposure " %24.17g (2*(e(ll)-restricted)) _n
file write o "complete" _n
file close o
exit, clear
