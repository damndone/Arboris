* Stata regress, vce(hc3), over the same settings. Run from this directory.
version 18
set linesize 255
import delimited using data.csv, clear asdouble case(preserve)
encode g, generate(gn)
capture program drop report
program define report
    args name
    matrix V = e(V)
    matrix B = e(b)
    display "CASE `name' N " %24.17g e(N) " DF " %24.17g e(df_r) " F " %24.17g e(F)
    local terms : colfullnames B
    local i = 0
    foreach term of local terms {
        local ++i
        if V[`i', `i'] > 0 {
            scalar b = B[1, `i']
            scalar s = sqrt(V[`i', `i'])
            display "TERM `term' " %24.17g b " " %24.17g s " " %24.17g 2 * ttail(e(df_r), abs(b / s)) " " %24.17g b - invttail(e(df_r), .025) * s
        }
    }
end
quietly regress y x1 x2, vce(hc3)
report numeric
quietly regress y x1 x2 i.gn, vce(hc3)
report categorical
quietly regress y x1 x2 i.gn [fw=fw], vce(hc3)
report frequency
quietly regress y x1 x2 i.gn [aw=aw], vce(hc3)
report analysis
quietly regress y x1 x2 x3, vce(hc3)
report omitted
quietly regress y x1 near x2, vce(hc3)
report near_collinear
quietly regress y x1 x2 in 1/12, vce(hc3)
report small
