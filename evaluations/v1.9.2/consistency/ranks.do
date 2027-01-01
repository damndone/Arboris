version 18
set more off
set varabbrev off
set type double
file open o using "stata.txt", write text
foreach n in 12 720 1000 {
    forvalues layout=0/2 {
        clear
        quietly set obs `=3*`n''
        generate block=floor((_n-1)/3)
        generate j=mod(_n-1,3)
        generate value=cond(`layout'==0,block+j,cond(`layout'==1,3*block+mod(block+j,3),floor((block+j)/2)))
        bysort block: egen r=rank(value)
        generate centered=r-2
        generate sq=centered^2
        quietly summarize sq, meanonly
        scalar within=r(sum)
        bysort j: egen total=total(centered)
        generate between=total^2/`n'^2
        quietly summarize between, meanonly
        scalar q=`n'*2*r(sum)/within
        file write o "block `n' `layout' " %26.17g (q) " 2 " %26.17g (-q/2) _n
    }
}
foreach n in 1900 3000 {
    clear
    quietly set obs `n'
    generate x=_n
    quietly signrank x=0
    scalar z=r(z)-.5/sqrt(r(Var_a))
    file write o "signed `n' " %26.17g (z) " " %26.17g (lnnormal(-z)) _n
    clear
    quietly set obs `=2*`n''
    generate x=_n
    generate g=(_n<=`n')
    quietly ranksum x, by(g)
    scalar z=r(z)-.5/sqrt(r(Var_a))
    file write o "group `n' " %26.17g (z) " " %26.17g (lnnormal(-z)) _n
}
forvalues rule=0/2 {
    clear
    quietly set obs 3000
    generate x=_n-1
    if `rule'==0 drop if x==0
    egen r=rank(x)
    generate positive=cond(x>0,r,0)
    generate sq=cond(`rule'==2,r,positive)^2
    quietly summarize sq, meanonly
    scalar denom=sqrt(r(sum))
    quietly summarize positive, meanonly
    scalar z=(r(sum)-1)/denom
    file write o "zeros `rule' " %26.17g (z) " " %26.17g (ln(2)+lnnormal(-z)) _n
}
file write o "allocation 520 " %26.17g (2*lnfactorial(520)-lnfactorial(1040)) _n
file write o "allocation 1030 " %26.17g (-1030*ln(2)) _n
clear
quietly set obs 3400
generate x=floor((_n-1)/2)
generate y=-floor(x/2)
quietly ktau x y
scalar z=r(score)/r(se_score)
file write o "tie " %26.17g (r(tau_b)) " " %26.17g (z) " " %26.17g (ln(2)+lnnormal(-abs(z))) _n
clear
quietly set obs 36
generate g=floor((_n-1)/12)
generate x=mod(_n-1,4)+1+g
quietly regress x i.g
file write o "residual " %26.17g (e(rss)) " " %26.17g (e(F)) " " %26.17g (Ftail(e(df_m),e(df_r),e(F))) _n
capture confirm file "rho.txt"
if !_rc {
    clear
    quietly infile double rho using "rho.txt"
    local n=_N
    quietly set obs 131073
    generate h=(_n-1)*64/(_N-1)
    generate weight=cond(_n==1|_n==_N,1,cond(mod(_n,2)==0,4,2))
    scalar a=(1e6-2)/2
    scalar b=.5
    scalar norm=b*ln(a)+(a+b-.5)*ln1p(b/a)-b+(1/(a+b)-1/a)/12-lngamma(b)
    forvalues j=1/`n' {
        scalar v=rho[`j']
        scalar lx=-ln1p(v^2/((1-v)*(1+v)))
        generate f=weight*exp(-h+(b-1)*ln(-expm1(lx-h/a)))
        quietly summarize f, meanonly
        scalar lp=a*lx-ln(a)+norm+ln(r(sum)*64/((_N-1)*3))
        file write o "large " %26.17g (v) " " %26.17g (lp) _n
        drop f
    }
}
clear
quietly set obs 16
generate x=1
generate g=(_n>8)
quietly ranksum x, by(g)
assert missing(r(z)) & r(Var_a)==0
egen r=rank(x)
quietly summarize r if !g, meanonly
scalar observed=r(sum)-36
generate u=8*r-36
assert u==observed
quietly count if u>=observed
file write o "point " %26.17g (observed) " " %26.17g (r(N)/_N) _n
file close o
