version 18
clear
set linesize 255
set obs 39
gen double x = mod(7*_n,13)-6
gen double z = mod(5*_n,17)-8
gen double u = mod(3*_n*_n+2*_n,19)-8
gen double endog = z+x+u
gen double y = 2*endog-x+u
gen double w = 1+mod(_n,4)
gen double count = mod(_n*_n+3*_n,7)
gen byte g = 1+(_n>3)+(_n>11)+(_n>18)+(_n>27)+(_n>32)
foreach method in HC1 HC2 HC3 CR1S {
    if "`method'"=="HC1" local variance robust
    if "`method'"=="HC2" local variance hc2
    if "`method'"=="HC3" local variance hc3
    if "`method'"=="CR1S" local variance cluster g
    quietly regress u x [aw=w], vce(`variance')
    matrix V = e(V)
    display "RESULT WLS_`method' " %24.17g V[2,2] " " %24.17g V[2,1] " " %24.17g V[1,2] " " %24.17g V[1,1]
}
quietly ivregress 2sls y x (endog=z), vce(robust) small
matrix V = e(V)
mata: v=st_matrix("V"); order=(3,2,1); printf("RESULT IV_HC1"); for (i=1;i<=3;i++) for (j=1;j<=3;j++) printf(" %24.17g",v[order[i],order[j]]); printf("\n")
quietly poisson count x, vce(robust) tolerance(1e-14) ltolerance(1e-15) nrtolerance(1e-15)
matrix V = e(V)*((e(N)-1)/e(N))
display "RESULT Poisson_HC0 " %24.17g V[2,2] " " %24.17g V[2,1] " " %24.17g V[1,2] " " %24.17g V[1,1]
foreach method in hc2 hc3 {
    quietly regress u x i.g, vce(`method')
    matrix V = e(V)
    local name = upper("`method'")
    display "RESULT DummyFE_`name' " %24.17g V[1,1]
}
