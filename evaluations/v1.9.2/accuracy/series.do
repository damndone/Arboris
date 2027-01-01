set more off
file open out using "stata.txt", write text
foreach name in sample blank declared literal nonfinite underflow {
    import delimited "`name'.csv", clear varnames(1) stringcols(_all)
    gen id = _n
    gen stamp = date(day,"YMD")
    drop if level == "" | ("`name'" == "declared" & level == "unavailable")
    gen double price = real(level)
    count if missing(price) | price <= 0
    if r(N) {
        levelsof id if missing(price) | price <= 0, local(bad)
        file write out "`name' invalid `bad'" _n
    }
    else {
        sort stamp
        gen double delta = 100 * (ln(price) - ln(price[_n-1]))
        file write out "`name' " (_N) " " (_N-1) _n
        file open returns using "stata-`name'.txt", write text
        forvalues i=2/`=_N' {
            file write returns (id[`i'-1]) " " (id[`i']) " " %25.17g (delta[`i']) _n
        }
        file close returns
    }
}
file close out
