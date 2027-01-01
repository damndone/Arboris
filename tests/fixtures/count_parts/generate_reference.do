* Stata 18 references for the count parts of zero-inflated and hurdle models. Run from this directory:
*   stata-mp -b do generate_reference.do
* Keep the lines that start with CASE or TERM; the rest of the log names the licence holder.
version 18
set linesize 255
import delimited using counts.csv, clear asdouble case(preserve)
capture program drop report
program define report
    args name
    matrix V = e(V)
    matrix B = e(b)
    display "CASE `name' " %24.17g e(ll) " " e(converged)
    forvalues i = 1/`=colsof(B)' {
        local eq : word `i' of `: coleq B'
        local term : word `i' of `: colnames B'
        display "TERM `eq' `term' " %24.17g B[1, `i'] " " %24.17g sqrt(V[`i', `i'])
    }
end
local tight "tolerance(1e-13) ltolerance(1e-15) nrtolerance(1e-14)"
quietly zip zip x1 x2 g, inflate(x1 g) `tight'
report zero_inflated_poisson
quietly zinb zinb x1 x2 g, inflate(x1 g) `tight'
report zero_inflated_negative_binomial
quietly tpoisson hurdle_poisson x1 x2 g if hurdle_poisson > 0, ll(0) `tight'
report hurdle_poisson
quietly tnbreg hurdle_negative_binomial x1 x2 g if hurdle_negative_binomial > 0, ll(0) `tight'
report hurdle_negative_binomial
