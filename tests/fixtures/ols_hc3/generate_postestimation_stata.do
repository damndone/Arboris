* Stata references for tests on an HC3 fit and for the per-imputation fits.
* Run from a directory holding postestimation/data.csv and multiple_imputation/imputed_*.csv.
version 18
set linesize 255
import delimited using data.csv, clear asdouble case(preserve)
quietly regress y x1 x2 x3, vce(hc3)
quietly test (x1 = 0) (x2 = 0)
display "RESULT wald_joint " %24.17g r(F) " " %24.17g r(df) " " %24.17g r(df_r) " " %24.17g r(p)
quietly test x1 - x2 = 1
display "RESULT wald_shifted " %24.17g r(F) " " %24.17g r(df) " " %24.17g r(df_r) " " %24.17g r(p)
quietly lincom x1 + 2*x2 - 0.5
display "RESULT lincom " %24.17g r(estimate) " " %24.17g r(se)
quietly nlcom _b[x1] / _b[x2]
matrix b = r(b)
matrix V = r(V)
display "RESULT nlcom " %24.17g b[1,1] " " %24.17g sqrt(V[1,1])
quietly margins, dydx(x1 x2)
matrix b = r(b)
matrix V = r(V)
display "RESULT margins " %24.17g b[1,1] " " %24.17g sqrt(V[1,1]) " " %24.17g b[1,2] " " %24.17g sqrt(V[2,2])
forvalues i = 1/5 {
    quietly import delimited using imputed_`i'.csv, clear asdouble case(preserve)
    quietly regress y x1 x2 x3, vce(hc3)
    display "RESULT imputed_`i' " %24.17g _se[_cons] " " %24.17g _se[x1] " " %24.17g _se[x2] " " %24.17g _se[x3]
}
