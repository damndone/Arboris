"""Grouped GLMs, ordered/multinomial likelihoods and a continuous-time Cox fit."""

import numpy as np
from scipy import special

from .common import wald
from .designs import transform


def _contrast_outputs(estimate, se_model, score_iid, cluster_influence, g, m, k, refusal=0):
    scale = g/(g-1)*(g*m-1)/(g*m-k)
    se_cluster = np.sqrt(scale*np.sum(cluster_influence**2,axis=1))
    return {"model":wald(estimate,se_model,.4,refusal=refusal),
            "HC0":wald(estimate,np.sqrt(score_iid),.4,refusal=refusal),
            "CR1S":wald(estimate,se_cluster,.4,g-1,refusal=refusal)}


def _grouped_outcomes(y, link, sampling_variance, k=2, refusal=0):
    size,g,m = y.shape
    a = np.repeat([0,1],g//2)
    narm = g*m//2
    mu = y.reshape(size,2,narm).mean(axis=2)
    eta, gradient = transform(link,mu)
    e = y-mu[:,a,None]
    influence = e*gradient[:,a,None]/narm
    v_model = np.sum(gradient**2*sampling_variance(mu)/narm,axis=1)
    return _contrast_outputs(eta[:,1]-eta[:,0],np.sqrt(v_model),
                             np.sum(influence**2,axis=(1,2)),influence.sum(axis=2),g,m,k,refusal)


def _nb_alpha(y):
    size = len(y)
    flat = y.reshape(size,-1)
    narm = flat.shape[1]//2
    mu = flat.reshape(size,2,narm).mean(axis=2)
    # Integer responses allow the digamma difference to be summed exactly
    # as sum_{j=0}^{y-1} 1/(shape+j), without evaluating special functions.
    support = np.arange(int(flat.max()))
    tails = np.stack([(flat>j).sum(axis=1) for j in support],axis=1) if len(support) else np.zeros((size,0))

    def profile_score(shape):
        return (tails/(shape[:,None]+support)).sum(axis=1)-narm*np.log1p(mu/shape[:,None]).sum(axis=1)

    low, high = np.full(size,.001), np.full(size,1e5)
    interior = (profile_score(low)>0) & (profile_score(high)<0)
    for _ in range(42):
        middle = np.sqrt(low*high)
        positive = profile_score(middle)>0
        low = np.where(positive,middle,low)
        high = np.where(positive,high,middle)
    return 1/np.sqrt(low*high), 2*(~interior)


def _categories(rng,size,g,m,clustered):
    probs = np.array([.3,.4,.3])
    if clustered:
        probs = rng.dirichlet(5*probs,size=(size,g))
        return rng.multinomial(m,probs)
    return rng.multinomial(m,probs,size=(size,g))


def _multinomial(counts,g,m):
    size = len(counts)
    arms = np.repeat([0,1],g//2)
    total = counts.reshape(size,2,g//2,3).sum(axis=2)
    # Saturated multinomial likelihood, contrast of the two nonredundant log odds.
    good = (total>0).all(axis=(1,2))
    safe = np.maximum(total,1)
    odds = np.log(safe[:,:,1]/safe[:,:,0])
    est = odds[:,1]-odds[:,0]
    influence = counts[:,:,1]/safe[:,arms,1] - counts[:,:,0]/safe[:,arms,0]
    v = np.sum(1/safe[:,:,1]+1/safe[:,:,0],axis=1)
    return _contrast_outputs(est,np.sqrt(v),v,influence,g,m,4,3*(~good))


def _ordinal(counts,g,m):
    size = len(counts)
    arm = np.repeat([0,1],g//2)
    totals = counts.reshape(size,2,g//2,3).sum(axis=2)
    theta = np.tile([special.logit(.3),special.logit(.7),0.],(size,1))
    # Rows are the two cumulative-cutoff gradients within each treatment arm.
    v = np.array([[[1.,0.,0.],[0.,1.,0.]],[[1.,0.,-1.],[0.,1.,-1.]]])
    category_difference = np.array([[1.,0.],[-1.,1.],[0.,-1.]])

    def derivatives(point):
        cum = special.expit(np.einsum("bp,ajp->baj",point,v))
        prob = np.stack((cum[...,0],cum[...,1]-cum[...,0],1-cum[...,1]),axis=2)
        valid = (prob>1e-12).all(axis=(1,2))
        p = np.maximum(prob,1e-12)
        first = cum*(1-cum)
        grad = np.einsum("kj,baj,ajp->bakp",category_difference,first,v)
        sc = grad/p[...,None]
        hess_p = np.einsum("kj,baj,ajp,ajq->bakpq",category_difference,first*(1-2*cum),v,v)
        info = np.einsum("bak,bakp,bakq->bpq",totals,sc,sc) - np.einsum(
            "bak,bakpq->bpq",totals/p,hess_p)
        score = np.einsum("bak,bakp->bp",totals,sc)
        return sc,info,score,valid

    good = (totals.sum(axis=1)>0).all(axis=1)
    for _ in range(40):
        sc,info,score,valid = derivatives(theta)
        good &= valid & (np.linalg.det(info)>1e-12)
        safe_info = np.where(good[:,None,None],info,np.eye(3))
        step = np.linalg.solve(safe_info,score[...,None])[...,0]
        step[~good] = 0
        theta += step
        if np.max(np.abs(step)) < 1e-11:
            break
    sc,info,score,valid = derivatives(theta)
    good &= valid & (np.abs(score).max(axis=1)<1e-7) & (np.linalg.det(info)>1e-12)
    safe_info = np.where(good[:,None,None],info,np.eye(3))
    column = np.linalg.inv(safe_info)[:,:,2]
    individual = np.einsum("bakp,bp->bak",sc,column)
    v_iid = np.sum(totals*individual**2,axis=(1,2))
    cluster_inf = np.sum(counts*individual[:,arm,:],axis=2)
    return _contrast_outputs(theta[:,2],np.sqrt(column[:,2]),v_iid,cluster_inf,g,m,3,3*(~good))


def cox_fit(times, event, arm, groups):
    """Breslow partial likelihood and Lin–Wei score residuals on untied event times."""
    size,n = times.shape
    order = np.argsort(times,axis=1,kind="stable")
    a = arm[order]
    died = np.take_along_axis(event,order,axis=1).astype(float)
    n1 = np.cumsum(a[:,::-1],axis=1)[:,::-1]
    n0 = np.arange(n,0,-1)-n1
    b = np.zeros(size)
    for _ in range(40):
        risk1 = np.exp(np.clip(b,-40,40))[:,None]*n1
        p = risk1/(risk1+n0)
        score = np.sum(died*(a-p),axis=1)
        info = np.sum(died*p*(1-p),axis=1)
        step = score/np.where(info>1e-12,info,np.nan)
        b += np.clip(np.nan_to_num(step),-2,2)
        if np.nanmax(abs(step),initial=0.) < 1e-12:
            break
    e = np.exp(np.clip(b,-40,40))[:,None]
    risk = n0+e*n1
    p = e*n1/risk
    score = np.sum(died*(a-p),axis=1)
    info = np.sum(died*p*(1-p),axis=1)
    good = (abs(score)<1e-7) & (info>1e-9) & (abs(b)<35)
    # Compensator for everybody in each failure's risk set, up to their exit.
    cumulative_hazard = np.cumsum(died/risk,axis=1)
    cumulative_covariate = np.cumsum(died*p/risk,axis=1)
    residual = died*(a-p) - np.where(a==1,e,1.)*(a*cumulative_hazard-cumulative_covariate)
    influence = residual/np.where(good,info,np.nan)[:,None]
    raw = np.empty((size,n))
    np.put_along_axis(raw,order,influence,axis=1)
    n_groups = int(groups.max())+1
    cluster = np.stack([raw[:,groups==g].sum(axis=1) for g in range(n_groups)],axis=1)
    return _contrast_outputs(b,1/np.sqrt(info),np.sum(raw**2,axis=1),cluster,n_groups,
                             n//n_groups,1,3*(~good))


def likelihood_cell(cell,rng,size):
    model,g,m,dependent = cell["model"],cell["g"],cell["m"],cell["clustered"]
    if model=="binary":
        prob = rng.beta(.35*5,.65*5,size=(size,g,1)) if dependent else .35
        y = rng.binomial(1,prob,size=(size,g,m))
        out = {}
        for link in ("logit","probit"):
            rows = _grouped_outcomes(y,link,lambda mu: mu*(1-mu))
            out.update({link+"_"+key:value for key,value in rows.items()})
        return out
    if model in ("ordinal","multinomial"):
        counts = _categories(rng,size,g,m,dependent)
        return _ordinal(counts,g,m) if model=="ordinal" else _multinomial(counts,g,m)
    if model=="cox":
        frailty = rng.gamma(1/.7,.7,size=(size,g,1)) if dependent else 1.
        failure = rng.exponential(size=(size,g,m))/frailty
        failure = failure.reshape(size,g*m)
        arm = np.repeat([0.,1.],g*m//2)
        return cox_fit(np.minimum(failure,1.),failure<=1.,arm,np.repeat(np.arange(g),m))
    if model=="poisson":
        rate = 1.5*rng.gamma(1/.7,.7,size=(size,g,1)) if dependent else 1.5
        y = rng.poisson(rate,size=(size,g,m))
        return _grouped_outcomes(y,"log",lambda mu: mu)
    gamma_shape = (size,g,1) if dependent else (size,g,m)
    y = rng.poisson(1.5*rng.gamma(1/.7,.7,size=gamma_shape),size=(size,g,m))
    fixed = _grouped_outcomes(y,"log",lambda mu: mu+.7*mu**2)
    alpha, refusal = _nb_alpha(y)
    ml = _grouped_outcomes(y,"log",lambda mu: mu+alpha[:,None]*mu**2,k=3,refusal=refusal)
    return {**{"fixed_"+k:v for k,v in fixed.items()}, **{"ML_"+k:v for k,v in ml.items()}}
