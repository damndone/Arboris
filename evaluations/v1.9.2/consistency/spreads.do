version 18
set more off
set varabbrev off
set type double
file open o using "stata.txt", write text
foreach gap in 100000 100000000 1000000000 1000000000000 {
    clear
    quietly set obs 90
    generate g=ceil(_n/30)
    generate double y=mod(_n-1,3)-1+cond(g==1,0,cond(g==2,`gap',-`gap'))
    quietly regress y i.g
    scalar raw=e(F)
    bysort g: egen double m=mean(y)
    generate double within=(y-m)^2
    quietly summarize within, meanonly
    scalar rss=r(sum)
    quietly summarize m
    scalar ratio=r(Var)*(r(N)-1)/2/(rss/87)
    assert reldif(ratio,43.5*`gap'^2)<1e-14
    file write o "spread `gap' " %25.17g (rss) " " %26.17e (ratio) " " %25.17g (-87/2*ln1p(2*ratio/87)) " " %25.17g (raw) _n
}
clear
input y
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
scalar mse=e(rss)/e(df_r)
file write o "effect " %25.17g (e(r2)) " " %25.17g ((e(mss)-e(df_m)*mse)/(e(mss)+e(rss)+mse)) _n
foreach power in -900 -300 0 300 900 {
    clear
    quietly set obs 15
    generate byte g=ceil(_n/5)
    generate double y=(cond(mod(_n,5)==2,3,cond(inlist(mod(_n,5),1,4),1,2))+cond(g==1,0,cond(g==2,2,1)))*2^`power'
    generate double s=y/2^`power'
    quietly ttest s==0 if g==1
    scalar one=r(t)
    scalar firstp=r(p)
    scalar lower=r(mu_1)-invttail(4,.025)*r(se)
    scalar upper=r(mu_1)+invttail(4,.025)*r(se)
    quietly ttest s if g!=3, by(g) welch
    scalar two=r(t)
    scalar twop=2*ttail(8,abs(two))
    scalar pool=sqrt((r(sd_1)^2+r(sd_2)^2)/2)
    scalar effect=(r(mu_1)-r(mu_2))/pool
    quietly regress s i.g
    file write o "unit `power' " %25.17g (one) " " %25.17g (firstp) " " %25.17g (two) " " %25.17g (twop) " " %25.17g (e(F)) " " %25.17g (Ftail(e(df_m),e(df_r),e(F))) " " %25.17g (effect) " " %25.17g (pool) " " %25.17g (lower) " " %25.17g (upper) _n
}
foreach n in 1900 3000 {
    clear
    quietly set obs `n'
    generate double y=_n
    quietly signrank y=0
    file write o "signed `n' " %25.17g (r(z)) " " %25.17g (ln(2)+lnnormal(-abs(r(z)))) _n
}
foreach n in 960 1300 {
    clear
    quietly set obs `=2*`n''
    generate g=(_n>`n')
    generate y=_n
    quietly ranksum y, by(g)
    scalar z=abs(r(z))-.5/sqrt(r(Var_a))
    quietly kwallis y, by(g)
    scalar rawh=r(chi2)
    egen double rank=rank(y)
    quietly regress rank i.g
    scalar h=e(r2)*(_N-1)
    file write o "groups `n' " %25.17g (z) " " %25.17g (ln(2)+lnnormal(-z)) " " %25.17g (h) " " %25.17g (ln(2)+lnnormal(-sqrt(h))) " " %25.17g (rawh) _n
}
foreach n in 172 200 {
    forvalues flips=0/1 {
        clear
        quietly set obs `n'
        generate x=_n
        generate y=cond(`flips' & _n<=2,3-_n,_n)
        quietly ktau x y
        assert round((1-r(tau_a))*`n'*(`n'-1)/4)==`flips'
        file write o "order `n' `flips' " %25.17g (ln(2*(1+(`n'-1)*`flips'))-lnfactorial(`n')) _n
    }
}
foreach n in 1700 2100 {
    clear
    quietly set obs `=2*`n''
    generate x=ceil(_n/2)
    generate y=-x
    quietly ktau x y
    scalar z=r(score)/r(se_score)
    file write o "ties `n' " %25.17g (z) " " %25.17g (ln(2)+lnnormal(-abs(z))) _n
}
foreach n in 720 1000 {
    quietly tabi `n' 1 \ 1 `n', chi2
    scalar chi=r(chi2)*(1-1/(`n'-1))^2
    file write o "chi `n' " %25.17g (chi) " " %25.17g (ln(2)+lnnormal(-sqrt(chi))) _n
}
foreach n in 522 702 {
    forvalues extra=0/1 {
        clear
        local a=`n'+1
        local b=`a'+`extra'
        quietly set obs `=`a'+1'
        generate k=_n-1
        generate double l=lnfactorial(`a')+lnfactorial(`b')-2*lnfactorial(`a'-k)-lnfactorial(k)-lnfactorial(`extra'+k)
        generate double w=exp(l-l[`a']) if l<=l[`a']
        quietly summarize w, meanonly
        scalar lp=ln(r(sum))+l[`a']-lnfactorial(`a'+`b')+lnfactorial(`a')+lnfactorial(`b')
        file write o "exact `n' `extra' " %25.17g (lp) _n
    }
}
foreach n in 600 1200 {
    clear
    quietly set obs `=2*`n''
    generate g=(_n>`n')
    generate double x=cond(mod(_n,2),-1,1)*cond(mod(_n-1,4)<2,1,.5)*cond(g,10,1)
    bysort g: egen double med=median(x)
    generate double dev=abs(x-med)
    quietly regress dev i.g
    scalar t=sqrt(e(F))
    scalar d=e(df_r)
    quietly summarize x if !g
    scalar first=r(Var)
    quietly summarize x if g
    scalar second=r(Var)
    scalar b=(d*ln((first+second)/2)-(`n'-1)*(ln(first)+ln(second)))/(1+1/d)
    clear
    quietly set obs 131073
    generate double h=(_n-1)*64/(_N-1)
    generate double w=cond(_n==1|_n==_N,1,cond(mod(_n,2)==0,4,2))
    scalar base=lngamma((d+1)/2)-lngamma(d/2)-ln(d*_pi)/2-(d+1)*ln1p(t^2/d)/2
    generate double area=w*exp(h/d-(d+1)*ln1p(t^2/(d+t^2)*expm1(2*h/d))/2)
    quietly summarize area, meanonly
    scalar lp=base+ln(2*t/d*r(sum)*64/((_N-1)*3))
    file write o "variance `n' " %25.17g (t^2) " " %25.17g (lp) " " %25.17g (b) " " %25.17g (ln(2)+lnnormal(-sqrt(b))) _n
}
forvalues scenario=1/4 {
    clear
    local data1 "5.75 8.25 4.5 7 3.25 6.5 2.75 5 4.25 2 3.5"
    local data2 "1.25 3.5 2 4.25 5 2.75 6.5 3.25 7 4.5 8.25 5.75"
    local data3 "1 3 2 5 4 8"
    local data4 "6 7 3 2 9 1 6 8 9 7 6 4"
    local seq = "`data`scenario''"
    quietly set obs `: word count `seq''
    generate double y=real(word("`seq'",_n))
    generate byte g=cond(`scenario'<=2,mod(_n-1,`scenario'+2),ceil(_n/cond(`scenario'==3,2,4)))
    quietly regress y i.g
    file write o "reference `scenario' " %25.17g (e(F)) " " %25.17g (Ftail(e(df_m),e(df_r),e(F))) _n
}
file close o
