version 18
set linesize 255
clear
set obs 17
generate double x = mod(7*_n,13)-6
generate double y = mod(3*_n*_n+2*_n,19)-8
generate byte g = 1+(_n>2)+(_n>6)+(_n>9)+(_n>14)
foreach method in HC1 HC2 HC3 CR1S {
    if "`method'"=="HC1" local variance robust
    if "`method'"=="HC2" local variance hc2
    if "`method'"=="HC3" local variance hc3
    if "`method'"=="CR1S" local variance cluster g
    quietly regress y x, vce(`variance')
    matrix V = e(V)
    display "RESULT `method' " %24.17g V[2,2] " " %24.17g V[2,1] " " %24.17g V[1,2] " " %24.17g V[1,1]
}
