* regress on a date, padded codes and a predictor around 1e12. Writes reference_stata.txt
version 18
set linesize 255
import delimited using data.csv, clear asdouble case(preserve) stringcols(3 4)
generate double day = daily(visit_date, "YMD") - daily("1970-01-01", "YMD")
encode code, generate(code_n)
encode zip, generate(zip_n)
file open out using reference_stata.txt, write replace
quietly regress outcome size i.code_n i.zip_n day big
matrix V = e(V)
quietly regress outcome size i.code_n i.zip_n day big, vce(hc3)
foreach term in _cons size 2.code_n 3.code_n 2.zip_n 3.zip_n day big {
    file write out "`term' " %24.17g (_b[`term']) " " %24.17g (sqrt(V[rownumb(V,"`term'"),colnumb(V,"`term'")])) " " %24.17g (_se[`term']) _n
}
file close out
