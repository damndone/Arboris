clear all
set more off
file open out using "stata.txt", write
foreach n in 64 120 253 {
    import delimited "sample`n'.csv", clear varnames(1) asdouble
    generate t = _n
    tsset t
    quietly ivregress 2sls y x (d=z)
    predict double err, residuals
    quietly regress d x z
    predict double fitted_d
    generate double score = (fitted_d+x)*err
    generate double product = score^2
    quietly summarize product, meanonly
    scalar s0 = r(sum)
    scalar s1 = 0
    local pilot = ceil(4*(`n'/100)^(2/9))
    forvalues k = 1/`pilot' {
        quietly replace product = score*L`k'.score
        quietly summarize product, meanonly
        scalar s0 = s0 + 2*r(sum)
        scalar s1 = s1 + 2*`k'*r(sum)
    }
    local lag = min(`n'-1,ceil(1.1447*(`n'*(s1/s0)^2)^(1/3)))
    quietly ivregress 2sls y x (d=z), vce(hac bartlett `lag')
    file write out "`n' `lag'"
    foreach term in _cons x d {
        file write out " " %24.17g (_b[`term'])
    }
    foreach term in _cons x d {
        file write out " " %24.17g (_se[`term'])
    }
    foreach term in _cons x d {
        file write out " " %24.17g (2*normal(-abs(_b[`term']/_se[`term'])))
    }
    file write out _n
}
file close out
