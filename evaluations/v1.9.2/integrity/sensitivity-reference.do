version 18
set more off
set varabbrev off
set type double
file open o using "stata.txt", write text
foreach name in complete post pre start multiple {
    import delimited using "`name'.csv", varnames(1) asdouble clear
    quietly summarize cohort if cohort > 0, meanonly
    local g = r(min)
    assert cohort == 0 | cohort == `g'
    generate byte treated = cohort != 0
    bysort unit: egen double previous = max(cond(year == `g'-1,y,.))
    generate double change = y - previous
    levelsof year, local(periods)
    local continuous = 1
    local prev = .
    foreach t of local periods {
        if `t' != `g'-1 {
            quietly summarize treated if year == `t' & !missing(change), meanonly
            if r(min) == r(max) continue
            quietly regress change treated if year == `t', vce(robust)
            file write o "`name'_`=`t'-`g'' " %24.17g (_b[treated]) " " %24.17g (_se[treated]*sqrt(e(df_r)/e(N))) _n
        }
        if `prev' != . & `t' - `prev' != 1 local continuous = 0
        local prev = `t'
    }
    file write o "`name'_continuous `continuous'" _n
}
import delimited using "complete.csv", varnames(1) asdouble clear
csdid y, time(year) gvar(cohort) ivar(unit) method(dripw) long2
estat event
matrix estimates = r(table)
matrix events = r(b)
matrix cov = r(V)
assert colsof(events)==6 & colnumb(events,"Tm3")==3 & colnumb(events,"Tp1")==6
mata:
real scalar radius(real scalar u, real scalar bound, real matrix v)
{
    real rowvector w
    real scalar se, bias, low, high, mid, j
    w = (u,1.5-2*u,.5,.5)
    se = sqrt(w*v*w')
    bias = bound*(abs(u)+2)
    low = 0
    high = bias + 12*se
    for (j=1;j<=70;j++) {
        mid = (low+high)/2
        if (normal((mid-bias)/se)-normal((-mid-bias)/se) < .95) low=mid
        else high=mid
    }
    return(high)
}

real rowvector smooth(real colvector b, real matrix v, real scalar bound)
{
    real rowvector d, w
    real scalar opt, low, high, u, x, y, j, span, center
    w = (0,1.5,.5,.5)
    d = (1,-2,0,0)
    opt = -(d*v*w')/(d*v*d')
    low = min((0,opt))
    high = max((0,opt))
    for (j=1;j<=80;j++) {
        x = (low+low+high)/3
        y = (high+high+low)/3
        if (radius(x,bound,v) < radius(y,bound,v)) high=y
        else low=x
    }
    u = bound ? (low+high)/2 : opt
    center = (w+u*d)*b
    span = radius(u,bound,v)
    return((center-span,center+span))
}

real matrix contrasts(real matrix a, real matrix v)
{
    real colvector x, se
    real scalar i, j
    real matrix h
    x = a*(0\0\1\-1)
    se = sqrt(diagonal(a*v*a'))
    h = J(0,cols(a),.)
    for (i=1;i<=rows(a);i++) if (x[i]>0) {
        for (j=1;j<=rows(a);j++) if (x[j]<0) {
            h = h \ ((a[i,.]/x[i]-a[j,.]/x[j]) / (se[i]/x[i]-se[j]/x[j]))
        }
    }
    return(h)
}

real scalar accepts(real colvector z, real matrix v, real matrix h)
{
    real scalar peak, i, k, scale, limit, rho, lower, upper
    real rowvector top, d
    real colvector scores
    scores = h*z
    peak = max(scores)
    if (peak<=0) return(1)
    k = selectindex(scores:==peak)[1]
    top = h[k,.]
    scale = sqrt(top*v*top')
    lower = -40
    upper = 40
    for (i=1;i<=rows(h);i++) if (i!=k) {
        d = top-h[i,.]
        rho = (d*v*top')/(scale^2)
        if (rho==0) continue
        limit = (peak-d*z/rho)/scale
        if (rho>0) lower=max((lower,limit))
        else upper=min((upper,limit))
    }
    return(normal(-peak/scale)-normal(-upper) >= .05*(normal(-lower)-normal(-upper)))
}

real rowvector relative(real colvector b, real matrix v, real scalar bound)
{
    real matrix pre, post, h, a
    real colvector grid, passed
    real rowvector w
    real scalar j, i
    pre = (-1,1,0,0\0,-1,0,0)
    post = (0,0,1,0\0,0,-1,1)
    pre = pre \ -pre
    post = post \ -post
    w = (0,0,.5,.5)
    grid = rangen(-20,20,1000)*sqrt(w*v*w')
    passed = J(rows(grid),1,0)
    for (j=1;j<=rows(pre);j++) {
        a = post - J(rows(post),1,bound)*pre[j,.]
        h = contrasts(a,v)
        for (i=1;i<=rows(grid);i++) {
            if (!passed[i]) passed[i] = accepts(b-(0\0\1\1)*grid[i],v,h)
        }
    }
    return(minmax(select(grid,passed)))
}

b = st_matrix("events")[1,3..6]'
V = st_matrix("cov")[3..6,3..6]
smoothbounds = relativebounds = J(0,2,.)
for (i=0;i<=4;i++) {
    smoothbounds = smoothbounds \ smooth(b,V,i/2*max(sqrt(diagonal(V))))
    relativebounds = relativebounds \ relative(b,V,i/2)
}
st_matrix("sd",vec(smoothbounds)')
st_matrix("rm",vec(relativebounds)')
end
foreach method in rm sd {
    file write o "`method'"
    forvalues i=1/10 {
        file write o " " %24.17g (`method'[1,`i'])
    }
    file write o _n
}
local names : colnames estimates
foreach term of local names {
    if !regexm("`term'", "^T(m|p)[0-9]+$") continue
    local event = cond(substr("`term'",2,1)=="m",-1,1)*real(substr("`term'",3,.))
    file write o "package_`event' " %24.17g (estimates[1,"`term'"]) " " %24.17g (estimates[2,"`term'"]) _n
}
estat simple
matrix simple = r(table)
file write o "package_average " %24.17g (simple[1,1]) " " %24.17g (simple[2,1]) _n
file write o "complete" _n
file close o
exit, clear
