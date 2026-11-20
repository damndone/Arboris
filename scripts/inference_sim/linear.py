"""Linear, weighted and cluster estimators on their sufficient statistics."""

from itertools import product

import numpy as np

from .common import normalize_sd, record, standardize, wald


def linear_fit(x, y, weights, kind):
    mass = np.broadcast_to(weights, y.shape)
    n = mass.sum(axis=1) if kind == "fw" else np.full(len(y), x.size)
    total = mass.sum(axis=1, keepdims=True)
    dx = x - (mass * x).sum(axis=1, keepdims=True) / total
    sxx = (mass * dx**2).sum(axis=1, keepdims=True)
    b = (mass * dx * y).sum(axis=1) / sxx[:, 0]
    resid = y - (mass * y).sum(axis=1, keepdims=True) / total - b[:, None] * dx
    single_hat = 1 / total + dx**2 / sxx
    hat = single_hat if kind == "fw" else mass * single_hat
    score_square = (dx * resid / sxx)**2 * (mass if kind == "fw" else mass**2)
    var = {"model": (mass * resid**2).sum(axis=1) / ((n - 2) * sxx[:, 0]),
           "HC0": score_square.sum(axis=1)}
    var["HC1"] = var["HC0"] * n / (n - 2)
    for name, power in (("HC2", 1), ("HC3", 2)):
        var[name] = (score_square / (1-hat)**power).sum(axis=1)
    return b, {name: np.sqrt(value) for name, value in var.items()}, hat, n


def _tail(tstar, observed, constants):
    # A constant nonzero multiplier reproduces the observed absolute statistic.
    exact = np.broadcast_to(constants, tstar.shape)
    less = (tstar < observed[:, None]) & ~exact
    equal = (tstar == observed[:, None]) | exact
    valid = np.isfinite(tstar).all(axis=1) & np.isfinite(observed)
    one_minus_p = (less.sum(axis=1) + .5 * equal.sum(axis=1)) / tstar.shape[1]
    return np.where(valid, one_minus_p, np.nan)


def _ordinary_wild(x, y, b, se, delta, rng):
    n = x.size
    sxx = x @ x
    leverage = 1/n + x**2/sxx
    hc_multiplier = x / (sxx * (1-leverage))
    results = np.empty((len(y), 2))
    for start in range(0, len(y), 8):
        ys = y[start:start+8]
        signs = rng.choice([-1., 1.], (len(ys), 199, n))
        constant = np.all(signs == signs[..., :1], axis=-1)
        for column, null in enumerate((0., -delta)):
            restricted = ys - null*x
            draws = signs * (restricted - restricted.mean(axis=1, keepdims=True))[:, None, :]
            slope = (draws @ x)/sxx
            residual = draws - draws.mean(axis=-1, keepdims=True) - slope[..., None]*x
            boot_se = np.sqrt(np.sum((residual * hc_multiplier)**2, axis=-1))
            observed = abs(b[start:start+len(ys)] - null) / se[start:start+len(ys)]
            results[start:start+len(ys), column] = _tail(abs(slope)/boot_se, observed, constant)
    invalid = ~np.isfinite(results).all(axis=1)
    return record(b, se, results[:, 0], results[:, 1], .95, 199, 4*invalid)


def linear_cell(cell, rng, wild, size):
    n, kind = cell["n"], cell["section"]
    if kind == "fw":
        support = np.array([-3., -1., 1., 3.]) / np.sqrt(5)
        sd = normalize_sd(np.sqrt(.25 + support**2))
        positive = rng.binomial(n//4, .5, (size, 4))
        weights = np.column_stack((positive, n//4-positive))
        x = np.tile(support, 2)
        y = np.broadcast_to(np.r_[sd, -sd], weights.shape)
    else:
        x = np.linspace(-1, 1, n)
        if cell.get("leverage") == "spike":
            x[-1] = 1.25*np.sqrt(n)
        x = standardize(x)
        variance = cell["variance"]
        if variance in ("fan", "precision"):
            sd = np.sqrt(.25 + x**2)
        elif variance == "tail":
            sd = np.sqrt(1 + 8*(abs(x) >= np.quantile(abs(x), .9)))
        elif variance == "misspecified":
            sd = .5 + abs(x - .5)
        else:
            sd = np.ones(n)
        weights = 1/(.25+x**2) if kind == "aw" else np.ones(n)
        y = rng.normal(size=(size, n)) * normalize_sd(sd)
    b, se, hat, nobs = linear_fit(x, y, weights, kind)
    delta = 2/np.sqrt(n)
    out = {name: wald(b, error, delta, nobs-2, hat.max(axis=1)) for name, error in se.items()}
    if "wild_HC3" in cell["methods"]:
        out["wild_HC3"] = _ordinary_wild(x, y, b, se["HC3"], delta, wild)
    return out


def cluster_fit(y, m):
    g = len(m)
    arms = np.repeat([0, 1], g//2)
    shares = m / np.bincount(arms, weights=m)[arms]
    group_mean = np.stack([(y[..., arms==a] * shares[arms==a]).sum(axis=-1) for a in (0, 1)], axis=-1)
    influences = (y - group_mean[..., arms]) * shares
    squared = influences**2
    scale = (g/(g-1)) * (m.sum()-1)/(m.sum()-2)
    se = {"CR1S": np.sqrt(scale * squared.sum(axis=-1)),
          "CR2_Satt": np.sqrt((squared/(1-shares)).sum(axis=-1)),
          "CR3": np.sqrt((squared/(1-shares)**2).sum(axis=-1))}
    trace, frobenius = 0., 0.
    for a in (0, 1):
        mass = m[arms==a]
        total = mass.sum()
        inv_adjustment = np.sqrt(1-mass/total)
        gram = (np.diag(mass)-np.outer(mass,mass)/total) / (
            total**2 * np.outer(inv_adjustment, inv_adjustment))
        trace += np.trace(gram)
        frobenius += (gram**2).sum()
    return group_mean[..., 1]-group_mean[..., 0], se, trace**2 / frobenius


def _cluster_wild(y, m, b, se, delta, method, rng):
    g = len(m)
    arm = np.repeat([0, 1], g//2)
    shares = m / np.bincount(arm, weights=m)[arm]
    scale = (g/(g-1)) * (m.sum()-1)/(m.sum()-2)
    weights = np.array([-1., 1.])
    exhaustive = method.endswith("exact")
    if "Webb" in method:
        weights = np.sign([-1,-1,-1,1,1,1])*np.sqrt([1.5,1,.5,.5,1,1.5])
    support = np.asarray(list(product(weights, repeat=g)))[None, :, :] if exhaustive else None
    count = support.shape[1] if exhaustive else 199
    decision = np.empty((len(y), 2))
    for start in range(0, len(y), 12):
        ys = y[start:start+12]
        multipliers = support if exhaustive else rng.choice(weights, (len(ys), count, g))
        constants = np.all(multipliers == multipliers[..., :1], axis=-1)
        for j, null in enumerate((0., -delta)):
            residuals = ys - null*arm
            residuals = residuals - (residuals @ (m/m.sum()))[:,None]
            draw = multipliers * residuals[:,None,:]
            means = np.stack([(draw[..., arm==a]*shares[arm==a]).sum(axis=-1) for a in (0,1)], axis=-1)
            boot_se = np.sqrt(scale*np.sum(((draw - means[..., arm])*shares)**2, axis=-1))
            boot_stats = abs(means[..., 1]-means[..., 0]) / boot_se
            observed = abs(b[start:start+len(ys)]-null)/se[start:start+len(ys)]
            decision[start:start+len(ys),j] = _tail(boot_stats, observed, constants)
    return record(b, se, decision[:,0], decision[:,1], .95, count,
                  4*(~np.isfinite(decision).all(axis=1)))


def cluster_cell(cell, rng, wild, size):
    g, rho = cell["g"], cell["rho"]
    m = np.full(g, 8. if cell["allocation"]=="balanced" else 4.)
    if cell["allocation"]=="unequal":
        m[[0,g//2]] = 24.
    sd = np.sqrt(rho + (1-rho)/m)
    y = rng.normal(size=(size,g))*sd
    b, se, nu = cluster_fit(y, m)
    delta = 2*np.sqrt(2*((m[:g//2]/m[:g//2].sum()*sd[:g//2])**2).sum())
    out = {name: wald(b, val, delta, nu if name=="CR2_Satt" else g-1) for name,val in se.items()}
    for name in cell["methods"]:
        if name.startswith("WCR"):
            out[name] = _cluster_wild(y,m,b,se["CR1S"],delta,name,wild)
    return out
