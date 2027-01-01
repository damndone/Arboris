version 18
set more off
set varabbrev off
file open o using "stata.txt", write text
local gaps ".83456789 2 10 500 .000001 0"
foreach n in 3 12 30 120 6 9 {
    gettoken gap gaps: gaps
    clear
    set obs `=3*`n''
    generate g=ceil(_n/`n')
    generate double y=mod(_n-1,3)-1+cond(g==2,`gap',cond(g==3,1/3,0))
    quietly regress y i.g
    scalar df=e(df_r)
    scalar rss=0
    forvalues arm=1/3 {
        quietly summarize y if g==`arm'
        scalar m`arm'=r(mean)
        scalar rss=rss+r(Var)*(r(N)-1)
    }
    scalar se=sqrt(rss/df/`n')
    scalar crit=invtukeyprob(3,df,.95)
    forvalues j=1/3 {
        scalar fitdiff=cond(`j'==1,_b[2.g],cond(`j'==2,_b[3.g],_b[3.g]-_b[2.g]))
        scalar diff=cond(`j'==1,m2-m1,cond(`j'==2,m3-m1,m3-m2))
        scalar q=abs(diff)/se
        scalar p=1-tukeyprob(3,df,q)
        mata: z=0::16384
        mata: t=z:*(pi()/6/16384)
        mata: weights=(2:+2:*mod(z,2)):-((z:==0):|(z:==16384))
        mata: v=-st_numscalar("df")/2*ln1p((st_numscalar("q")^2/(2*st_numscalar("df"))):/cos(t):^2)
        mata: st_numscalar("lp",max(v)+ln(quadcross(weights, exp(v:-max(v)))/49152))
        file write o %8.0g (`n') " " %8.0g (`j') " " %9.0g (df) " " %26.17g (q) " " %26.17g (diff) " " %26.17g (diff-crit*se) " " %26.17g (diff+crit*se) " " %26.17g (p) " " %26.17g (lp) " " %26.17g (fitdiff) " " %26.17g (e(rss)) _n
    }
}
foreach k in 2 4 5 9 20 {
    clear
    set obs `k'
    generate g=_n
    generate size=6+3*mod(_n,4)
    expand size
    sort g
    generate double y=mod(_n-1,3)-1+g/`k'
    quietly regress y i.g
    scalar df=e(df_r)
    scalar se=_se[`k'.g]/sqrt(2)
    scalar diff=_b[`k'.g]
    scalar q=abs(diff)/se
    scalar crit=invtukeyprob(`k',df,.95)
    scalar p=1-tukeyprob(`k',df,q)
    file write o "0 " %8.0g (`k') " " %9.0g (df) " " %26.17g (q) " " %26.17g (diff) " " %26.17g (diff-crit*se) " " %26.17g (diff+crit*se) " " %26.17g (p) " " %26.17g (ln(p)) _n
}
clear
set obs 36
generate g=ceil(_n/12)
generate double y=g
bysort g: egen double within=sd(y)
assert within==0
quietly summarize y
assert r(Var)>0
file close o

mata:
real scalar upper(real scalar q, real scalar k, real scalar df)
{
    real colvector x,u,w,f,c,s
    real scalar j,h
    x=(0::512):*(22/512):-11
    u=max((0,sqrt(df)-12)):+(0::512):*((sqrt(df)+12-max((0,sqrt(df)-12)))/512)
    w=(2:+2:*mod(0::512,2)):-((0::512):==0):-((0::512):==512)
    s=w:*normalden(x):*(22/1536)
    h=(u[513]-u[1])/1536
    c=normal(x)
    f=J(513,1,0)
    for (j=1;j<=513;j++) {
        f[j]=k*quadcross(s,(normal(x:+q*u[j]/sqrt(df)):-c):^(k-1))
    }
    return(1-h*quadcross(w,f:*chi2den(df,u:^2):*u:*2))
}
end
file open u using "conditional.txt", write text
foreach k in 2 4 5 9 20 {
    clear
    set obs `k'
    generate size=6+3*mod(_n,4)
    quietly summarize size, meanonly
    scalar df=r(sum)-`k'
    scalar q=(1-1/`k')/sqrt(.5*(2/3)*(df+`k')/df*(1/size[`k']+1/size[1]))
    scalar crit=invtukeyprob(`k',df,.95)
    mata: st_numscalar("condp",upper(st_numscalar("q"),`k',st_numscalar("df")))
    mata: st_numscalar("critp",upper(st_numscalar("crit"),`k',st_numscalar("df")))
    file write u "-1 `k' " %9.0f (df) " " %26.17g (q) " " %26.17g (condp) " " %26.17g (crit) " " %26.17g (critp) _n
}
clear
set obs 131073
generate double h=(_n-1)*64/(_N-1)
generate double weight=cond(_n==1|_n==_N,1,cond(mod(_n,2)==0,4,2))
foreach d in 100000 1000000 10000000 {
    scalar a=`d'/2
    foreach q in 1 2 3 9 {
        scalar b=`q'/2
        scalar normalization=b*ln(a)+(a+b-.5)*ln1p(b/a)-b+(1/(a+b)-1/a)/12-lngamma(b)
        foreach z in 38 40 100 {
            scalar lx=-ln1p(`z'^2/`d')
            generate double f=weight*exp(-h+(b-1)*ln(-expm1(lx-h/a)))
            quietly summarize f, meanonly
            scalar lp=a*lx-ln(a)+normalization+ln(r(sum)*64/((_N-1)*3))
            file write u "-2 `d' `q' `z' " %26.17g (lp) _n
            drop f
        }
    }
}
file close u

clear
input double y
1
2
1
2
3
end
file open v using "limits.txt", write text
foreach mu in 0 3 {
    quietly ttest y == `mu'
    file write v "-3 `mu' " %26.17g (-r(t)) " " %9.0g (r(df_t)) " " %26.17g (min(1,3*r(p))) _n
}
capture confirm file "quantiles.txt"
if !_rc {
    clear
    quietly infile double k double df double q using "quantiles.txt"
    forvalues i=1/`=_N' {
        mata: st_numscalar("p",upper(st_data(`i',"q"),st_data(`i',"k"),st_data(`i',"df")))
        file write v "-4 " %8.0g (k[`i']) " " %9.0g (df[`i']) " " %26.17g (q[`i']) " " %26.17g (p) _n
    }
}
file close v

file open w using "locations.txt", write text
clear
input double d
1
3
2
1
2
end
generate double zero=0
foreach unit in 1e-20 1 1e20 {
    generate double scaled=d*`unit'
    quietly ttest scaled==zero
    scalar rawt=r(t)
    scalar rawp=r(p)
    generate double unit_free=scaled/`unit'
    quietly ttest unit_free==zero
    file write w "-5 `unit' " %26.17g (r(t)) " " %26.17g (r(p)) " " %26.17g (rawt) " " %26.17g (rawp) _n
    drop unit_free
    drop scaled
}
foreach y in 0 2 -.3 {
    generate double identical=`y'
    quietly summarize identical
    assert r(Var)==0
    drop identical
}
clear
foreach p in .04 .026 {
    set obs 4
    generate double prob=cond(_n==3,`p',cond(_n==4,.6,0))
    generate double adj=prob*_N/_n
    gsort -prob
    replace adj=min(adj,adj[_n-1]) if _n>1
    file write w "-6 `p' " %26.17g (adj[2]) _n
    drop prob adj
}
clear
set obs 240
generate double d=mod(_n-1,3)-1+500
quietly ttest d==0
scalar df1=r(df_t)
scalar z1=r(t)
clear
set obs 1200
generate double x=_n-1
generate double y=x+2*mod(x,13)
quietly correlate x y
scalar z2=r(rho)
quietly spearman x y
scalar z3=r(rho)
scalar df2=_N-2
scalar df3=df2
clear
set obs 131073
generate double h=(_n-1)*64/(_N-1)
generate double weight=cond(_n==1|_n==_N,1,cond(mod(_n,2)==0,4,2))
forvalues j=1/3 {
    scalar a=df`j'/2
    scalar lx=cond(`j'==1,-ln1p(z`j'^2/df`j'),ln((1-z`j')*(1+z`j')))
    generate double f=weight*exp(-h)/sqrt(-expm1(lx-h/a))
    quietly summarize f, meanonly
    scalar lp=a*lx-ln(a)+lngamma(a+.5)-lngamma(a)-lngamma(.5)+ln(r(sum)*64/((_N-1)*3))
    file write w "-7 `j' " %26.17g (z`j') " " %9.0g (df`j') " " %26.17g (lp) _n
    drop f
}
file close w

file open aout using "family.txt", write text
foreach n in 30 240 {
    clear
    set obs `=3*`n''
    generate g=ceil(_n/`n')
    generate double v=mod(_n-1,3)-1+cond(g==2,cond(`n'==30,10,500),cond(g==3,1/3,0))
    quietly regress v i.g
    scalar lf=-.5*e(df_r)*ln1p((_b[2.g]/_se[2.g])^2/e(df_r))
    scalar rss=e(rss)
    bysort g: egen double center=mean(v)
    generate double residual2=(v-center)^2
    quietly summarize residual2,meanonly
    scalar ss=r(sum)
    scalar direct=-.5*e(df_r)*ln1p((center[1]-center[`n'+1])^2*`n'/(2*ss))
    quietly ttest v if g<3,by(g) unequal
    scalar q=abs(r(t))*sqrt(2)
    scalar df=r(df_t)
    mata: z=0::16384
    mata: weights=(2:+2:*mod(z,2)):-((z:==0):|(z:==16384))
    foreach m in 3 1 {
        mata: theta=z:*(pi()/(2*`m'*16384))
        mata: v=-st_numscalar("df")/2*ln1p((st_numscalar("q")^2/(2*st_numscalar("df"))):/cos(theta):^2)
        mata: st_numscalar("lp`m'",max(v)+ln(quadcross(weights,exp(v:-max(v)))/49152))
    }
    file write aout "-8 `n' " %26.17g (q) " " %9.0g (df) " " %26.17g (lp3) " " %26.17g (lp1) " " %26.17g (lf) " " %26.17g (rss) " " %26.17g (ss) " " %26.17g (direct) _n
}
file close aout

file open offsets using "offsets.txt", write text
clear
input double y
1
3
1
2
4
3
3
4
2
4
2
1
2
3
5
end
generate g=ceil(_n/5)
quietly regress y i.g
scalar mF=e(F)
scalar mP=Ftail(2,12,mF)
scalar mR=e(r2)
scalar scheffe=Ftail(2,12,(_b[2.g]/_se[2.g])^2/2)
scalar q=abs(_b[2.g])*sqrt(5)/e(rmse)
mata: st_numscalar("ptuk",upper(st_numscalar("q"),3,12))
quietly ttest y if g<3,by(g) unequal
scalar q=abs(r(t))*sqrt(2)
scalar df=r(df_t)
scalar bon=min(1,3*r(p))
mata: z=0::16384
mata: t=z:*(pi()/(6*16384))
mata: weights=(2:+2:*mod(z,2)):-((z:==0):|(z:==16384))
mata: v=-st_numscalar("df")/2*ln1p((st_numscalar("q")^2/(2*st_numscalar("df"))):/cos(t):^2)
mata: st_numscalar("gh",quadcross(weights,exp(v))/49152)
file write offsets "-9 " %26.17g (mF) " " %26.17g (mP) " " %26.17g (mR) " " %26.17g (ptuk) " " %26.17g (bon) " " %26.17g (gh) " " %26.17g (scheffe) _n
clear
input double k double d double x
80 7 .1
100 1.5 .0001
100 99 .1
100 1000000 .0001
end
generate double bound=ln(k)+(k-1)*ln(x/sqrt(_pi*d))+lngamma(d/2+(k-1)/2)-lngamma(d/2)
assert bound<ln(c(epsdouble)/4)
forvalues j=1/4 {
    file write offsets "-10 " %9.0g (k[`j']) " " %26.17g (d[`j']) " " %26.17g (x[`j']) " " %26.17g (bound[`j']) _n
}
file close offsets

clear
set obs 4
generate double p=cond(_n==1,0,cond(_n==2,.026,cond(_n==3,.6,.)))
quietly count if !missing(p)
scalar eligible=r(N)
generate double holm=p*(eligible-_n+1)
replace holm=max(holm,holm[_n-1]) if !missing(p) & _n>1
generate double bh=p*eligible/_n
gsort -p
replace bh=min(bh,bh[_n-1]) if !missing(p) & _n>1
quietly summarize holm if p==.026,meanonly
scalar ah=r(mean)
quietly summarize bh if p==.026,meanonly
scalar ab=r(mean)
file open corrections using "across.txt", write text
file write corrections "-11 " %9.0g (eligible) " " %26.17g (ah) " " %26.17g (ab) _n
file close corrections
