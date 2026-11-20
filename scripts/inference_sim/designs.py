"""Ordered-score, weak-IV, survey and design-specific inferential contrasts."""

import numpy as np
from scipy import signal, special, stats

from .common import Z95, normalize_sd, record, wald


def iv_cell(cell, rng, size):
    n, q, lam = cell["n"], cell["q"], cell["concentration"]
    grid = np.linspace(-1, 1, n)
    base = np.column_stack([grid**j for j in range(1,q+1)])
    u, r = np.linalg.qr(base - base.mean(axis=0))
    z = u * np.sign(np.diag(r)) * np.sqrt(n)
    sd = normalize_sd(np.sqrt(.5+z[:,0]**2))
    v, noise = rng.normal(size=(2,size,n))
    d = z.sum(axis=1)*np.sqrt(lam/(n*q)) + sd*v
    y = sd*(.7*v+np.sqrt(1-.7**2)*noise)
    d = d - d.mean(axis=1,keepdims=True)
    y = y - y.mean(axis=1,keepdims=True)
    pi = d @ z/n
    dhat = pi @ z.T
    ss = np.sum(dhat**2,axis=1)
    b = np.sum(dhat*y,axis=1)/ss
    structural = y - b[:,None]*d
    se = np.sqrt(np.sum((dhat*structural)**2,axis=1))/ss
    first_resid = d - dhat
    # n trace[Var(pi_hat)] under the first-stage HC0 sandwich, Z'Z=nI.
    trace = np.sum(first_resid**2 * np.sum(z*z,axis=1),axis=1)/n
    effective = ss / trace
    delta = .5
    out = {"IV_HC0": wald(b,se,delta,diagnostic=effective)}
    robust, classic = [], []
    for null in (0., -delta):
        aux = y-null*d
        a = aux @ z/n
        e = aux-a @ z.T
        meat = np.einsum("bn,ni,nj->bij", e**2, z, z, optimize=True)/n**2
        robust.append(np.sum(a*np.linalg.solve(meat,a[...,None])[...,0],axis=1))
        classic.append(n*np.sum(a**2,axis=1)*(n-q-1)/(q*np.sum(e**2,axis=1)))
    out["AR_HC0"] = record(b,np.nan,*robust,stats.chi2.ppf(.95,q),effective)
    out["AR_F"] = record(b,np.nan,*classic,stats.f.ppf(.95,q,n-q-1),effective)
    if q==1:
        knots = [4.,4.09,4.229,4.449,4.803,5.393,6.44,8.473,13.048,27.058,49.495,83.823,104.67]
        values = [np.inf,18.656,14.859,11.834,9.425,7.507,5.979,4.762,3.793,3.021,2.406,2.147,2.006,1.96]
        critical = np.asarray(values)[np.searchsorted(knots,effective,side="right")]
        critical[effective>104.67] = Z95
        out["tF_table_bound"] = record(b,se,abs(b)/se,abs(b+delta)/se,critical,effective)
    return out


def ar1(rng, shape, rho):
    draws = rng.normal(size=shape)
    draws *= np.sqrt(1-rho**2)
    draws[...,0] /= np.sqrt(1-rho**2)
    return signal.lfilter([1.], [1.,-rho], draws, axis=-1)


def hac_cell(cell, rng, size):
    n, rho = cell["n"],cell["rho"]
    y = ar1(rng,(size,n),rho)
    b = y.mean(axis=1)
    e = y-b[:,None]
    delta = 2*np.sqrt((1+rho)/((1-rho)*n))
    out = {"iid_t":wald(b,y.std(axis=1,ddof=1)/np.sqrt(n),delta,n-1)}
    for name, lag in (("HAC_rule",int(4*(n/100)**(2/9))),("HAC_sqrt",int(np.sqrt(n)))):
        meat = np.sum(e*e,axis=1)
        for j in range(1,lag+1):
            meat += 2*(1-j/(lag+1))*np.sum(e[:,j:]*e[:,:-j],axis=1)
        out[name] = wald(b,np.sqrt(meat)/n,delta,diagnostic=lag)
    return out


def transform(link, mu):
    if link=="identity":
        return mu, np.ones_like(mu)
    if link=="log":
        return np.log(mu), 1/mu
    if link=="logit":
        return special.logit(mu), 1/(mu*(1-mu))
    quantile = special.ndtri(mu)
    return quantile, 1/stats.norm.pdf(quantile)


def survey_cell(cell, rng, size):
    m = cell["psus"]
    frame = np.arange(24)
    prob = (1+frame/8) / np.sum(1+frame/8)
    j = rng.choice(frame, (size,2,m), p=prob)
    w = 1/prob[j]
    shares = w/w.sum(axis=2,keepdims=True)
    out = {}
    for link in ("identity","logit","probit","log"):
        if link=="identity":
            mean = j/8
            within = np.zeros_like(mean)
        elif link=="log":
            count = 3+j%8
            mean = count/4
            within = (count%4)*(1-(count%4)/4)
        else:
            mean = (1+j%3)/4
            within = 4*mean*(1-mean)
        mu = np.sum(shares*mean,axis=2)
        eta, deriv = transform(link,mu)
        dev = mean-mu[...,None]
        between = np.sum((shares*dev)**2,axis=2)
        design_var = between*m/(m-1)
        # Four subject contributions per draw; same full-sample score derivative.
        iid_var = np.sum(shares**2*(4*dev**2+within),axis=2)/16
        iid_var *= 8*m/(8*m-2)
        estimate = eta[:,1]-eta[:,0]
        out[link+"_design"] = wald(estimate,np.sqrt(np.sum(deriv**2*design_var,axis=1)),.35,2*(m-1))
        out[link+"_iid"] = wald(estimate,np.sqrt(np.sum(deriv**2*iid_var,axis=1)),.35,8*m-2)
    return out


def quantile_cell(cell,rng,size):
    per = cell["per_arm"]
    shape = (size,2,per)
    y = rng.normal(size=shape) if cell["dist"]=="gaussian" else rng.exponential(size=shape)-np.log(2)
    med = np.median(y,axis=2)
    e = y-med[...,None]
    n = 2*per
    h = n**(-1/3)*Z95**(2/3)*(1.5*stats.norm.pdf(0)**2)**(1/3)
    while .5-h <= 0 or .5+h >= 1:
        h /= 2
    pooled = e.reshape(size,n)
    q25,q75 = np.quantile(pooled,[.25,.75],axis=1)
    bw = (special.ndtri(.5+h)-special.ndtri(.5-h))*np.minimum(pooled.std(axis=1,ddof=1),(q75-q25)/1.34)
    density = stats.norm.pdf(e/bw[:,None,None])/bw[:,None,None]
    se = np.sqrt(np.sum(.25*per/density.sum(axis=2)**2,axis=1))
    return {"quantile_kernel":wald(med[:,1]-med[:,0],se,.4,n-2,bw)}


def staggered_cell(cell,rng,size):
    g = cell["g"]
    group = np.repeat([2,3,9],g//3)
    y = ar1(rng,(size,g,5),.55)
    out = {}
    for name in ("CS_IF","SA_IW_fixed_IF","dCDH_IF"):
        estimate = np.zeros(size)
        influence = np.zeros((size,g))
        for f in (2,3):
            changes = y[:,:,f]-y[:,:,f-1]
            treated = group==f
            controls = group>f if name=="dCDH_IF" else group==9
            for members, sign in ((treated,1),(controls,-1)):
                m = int(members.sum())
                vals = changes[:,members]
                avg = vals.mean(axis=1)
                estimate += sign*.5*avg
                factor = np.sqrt(m/(m-1)) if name=="dCDH_IF" else 1.
                influence[:,members] += sign*.5*factor*(vals-avg[:,None])/m
        out[name] = wald(estimate,np.sqrt(np.sum(influence**2,axis=1)),.65)
    return out


def lmm_cell(cell,rng,size):
    g,m = cell["g"],cell["m"]
    y = np.sqrt(.65)*rng.normal(size=(size,g,1))+np.sqrt(.35)*rng.normal(size=(size,g,m))
    means = y.mean(axis=2)
    arms = means.reshape(size,2,g//2)
    b = arms[:,1].mean(axis=1)-arms[:,0].mean(axis=1)
    s2 = np.sum((arms-arms.mean(axis=2,keepdims=True))**2,axis=(1,2))/(g-2)
    within = np.sum((y-means[...,None])**2,axis=(1,2))/(g*(m-1))
    re_var = s2-within/m
    se = np.sqrt(s2*4/g)
    refusal = 2*(re_var<=0)
    return {"REML_z":wald(b,se,.8,diagnostic=re_var,refusal=refusal),
            "REML_t":wald(b,se,.8,g-2,re_var,refusal)}


def anova_cell(cell,rng,size):
    n0,n1 = cell["n0"],cell["n1"]
    c = rng.normal(size=(size,n0))*(2 if cell["hetero"] else 1)
    a = rng.normal(size=(size,n1))
    b = a.mean(axis=1)-c.mean(axis=1)
    v0,v1 = c.var(axis=1,ddof=1),a.var(axis=1,ddof=1)
    df = n0+n1-2
    pooled = ((n0-1)*v0+(n1-1)*v1)/df
    ci = v0/n0+v1/n1
    nu = ci**2 / ((v0/n0)**2/(n0-1)+(v1/n1)**2/(n1-1))
    # Absolute t and its t critical value are exactly the one-df F decision.
    return {"classical_F":wald(b,np.sqrt(pooled*(1/n0+1/n1)),.5,df),
            "HC3_Wald":wald(b,np.sqrt(v0/(n0-1)+v1/(n1-1)),.5,df),
            "Welch":wald(b,np.sqrt(ci),.5,nu)}
