version 18
set more off
set varabbrev off
set type double
file open o using "results.txt", write text
import delimited using "../../limits01/limits.csv", varnames(1) asdouble clear
generate double radius=cond(missing(df), invnormal((1+coverage)/2), invttail(df,(1-coverage)/2))*se
generate double distance=critical*se
assert !missing(radius) & !missing(low) & !missing(high)
assert missing(bandlo)==missing(distance) & missing(bandhi)==missing(distance)
generate double pointwise=max(abs(estimate-radius-low), abs(estimate+radius-high))
generate double simultaneous=max(abs(estimate-distance-bandlo), abs(estimate+distance-bandhi))
foreach series in pointwise simultaneous {
    quietly summarize `series', meanonly
    file write o "`series' " (2*r(N)) " " %23.16g (r(max)) _n
    assert r(max)<1e-12
}
file write o "complete" _n
file close o
exit, clear
