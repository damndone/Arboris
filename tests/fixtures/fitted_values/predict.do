version 18
set more off
args source
file open results using "predict-stata.txt", write text
foreach case in logit probit poisson rate nb2 nb1 fixed {
    local sample = cond("`case'"=="nb1","nb1","nb2")
    quietly import delimited using "`source'/`sample'.csv", varnames(1) asdouble clear
    gen byte selected = y > 1
    gen double duration = 0.5 + abs(x1)
    local controls "tolerance(1e-13) ltolerance(1e-14) nrtolerance(1e-13)"
    local response "y"
    local type "n"
    if inlist("`case'", "logit","probit") {
        local response "selected"
        local type "pr"
        quietly `case' selected x1 x2, `controls'
    }
    if "`case'" == "poisson" quietly poisson y x1 x2, `controls'
    if "`case'" == "rate" quietly poisson y x1 x2, exposure(duration) `controls'
    if "`case'" == "nb2" quietly nbreg y x1 x2, dispersion(mean) `controls'
    if "`case'" == "nb1" quietly nbreg y x1 x2, dispersion(constant) `controls'
    if "`case'" == "fixed" {
        local type "mu"
        quietly glm y x1 x2, family(nbinomial 0.5) link(log) `controls'
    }
    assert e(converged) == 1
    predict double xb, xb
    predict double mean, `type'
    gen double residual = `response' - mean
    file write results "`case'"
    foreach term in _cons x1 x2 {
        file write results " " %24.17g (_b[`term'])
    }
    foreach power in 1 2 {
        foreach name in xb mean residual {
            gen double samplevalue = `name'^`power'
            quietly summarize samplevalue, meanonly
            file write results " " %24.17g (r(mean))
            drop samplevalue
        }
    }
    file write results _n
    format xb mean residual %24.17g
    export delimited xb mean residual using "`case'-stata.txt", delimiter(" ") novarnames datafmt
}
file close results
