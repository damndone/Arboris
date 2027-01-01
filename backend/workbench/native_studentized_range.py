"""Tukey p-values through native/studentized_range: same integrals, across threads.

Only QUADPACK's loop moves to C++; the integrand stays SciPy's compiled function, so results
equal scipy.stats.studentized_range bit for bit (tests/test_native_studentized_range.py). Only
an absent extension selects the reference; a broken one fails. The bits depend on how this
SciPy was compiled, so the extension proves itself once and stands aside if SciPy disagrees.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import importlib.util
import logging
import math
import os
from pathlib import Path
import sysconfig

import numpy as np
from scipy import optimize, special
from scipy.stats import _stats, studentized_range

_LOG = logging.getLogger(__name__)
_EXTENSION = "_studentized_range" + sysconfig.get_config_var("EXT_SUFFIX")
_MAX_THREADS = 8


def _cdf(module, q: np.ndarray, k: float, df: float) -> np.ndarray:
    logconst = _stats._studentized_range_cdf_logconst(k, df)
    raw = module.cdf_many(_stats.__pyx_capi__["_studentized_range_cdf"], q.tobytes(), k, df, logconst,
                          min(os.cpu_count() or 1, _MAX_THREADS))
    return np.clip(np.frombuffer(raw), 0, 1)


def _agrees_with_reference(module) -> bool:
    q = np.array([.05, .9, 2.3, 3.7, 5.1, 8.4, 21.0])
    return all(np.array_equal(_cdf(module, q, k, df), studentized_range.cdf(q, k, df))
               for k, df in ((3.0, 100.0), (7.0, 12.0)))


@lru_cache(maxsize=1)
def _native():
    path = Path(__file__).resolve().parents[2] / "local/native-studentized-range" / _EXTENSION
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("_studentized_range", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if module.ABI_VERSION != 1:
        raise RuntimeError("native studentized range ABI mismatch; rebuild with native/studentized_range/build.py")
    if not _agrees_with_reference(module):
        _LOG.warning("native studentized range differs from this SciPy; using the reference")
        return None
    return module


_fit_tail = ContextVar("tukey_fit_tail", default=None)


@contextmanager
def exact_tukey_tails():
    """Share this fit's log probabilities between statsmodels and the precision-preserving report."""
    tail = lru_cache(maxsize=None)(studentized_log_tail)
    token = _fit_tail.set(tail)
    try:
        yield tail
    finally:
        _fit_tail.reset(token)


def tukey_pvalue(k, df, q):
    """statsmodels' get_tukey_pvalue. q of 0 is the support's edge, where SciPy returns exactly 1."""
    values = np.asarray(q, dtype=np.float64)
    tail = _fit_tail.get()
    if (tail is not None and values.ndim == 1 and k > 1 and df > 0
            and np.all(np.isfinite(values) & (values >= 0))):
        return np.fromiter((math.exp(tail(x, k, df)) for x in values), dtype=np.float64, count=values.size)
    module = _native()
    if (module is None or values.ndim != 1 or not k > 1 or not 0 < df < 100000
            or not np.all(np.isfinite(values) & (values >= 0))):
        return studentized_range.sf(q, k, df)
    inside = values > 0
    result = np.ones(values.shape)
    result[inside] = 1.0 - _cdf(module, np.ascontiguousarray(values[inside]), float(k), float(df))
    return result


@lru_cache(maxsize=16)
def _range_rule(order):
    x, w = special.roots_legendre(96)
    u, v = special.roots_hermitenorm(order)
    positive = u > 0
    return (x+1)/2, w/2, u[positive], v[positive]*math.sqrt(2/math.pi)


def studentized_log_tail(q, k, df):
    """Condition on a pair exceeding q and integrate the chance the remaining means lie between it."""
    from .econometrics.normalize import log_tail

    if not np.isfinite([q, df]).all() or q < 0 or df <= 0 or k < 2:
        raise ValueError("Check the range, number of groups and residual degrees of freedom.")
    if not q:
        return 0.
    log_width = math.log(q) + .5*(math.log1p((k-1)/df)-math.log(2*math.pi))
    if math.log(k)+(k-1)*log_width < math.log(math.ulp(1.)/4):
        return 0.
    t = q/math.sqrt(2)
    pair = 2*special.stdtr(df, -t)
    log_pair = math.log(pair) if pair >= np.finfo(float).tiny else log_tail(t, df)
    if k == 2:
        return log_pair
    maximum = log_pair + math.log(math.comb(k, 2))
    center = t/math.hypot(1, t/math.sqrt(df))
    eps = np.finfo(float).eps
    cutoff = -math.sqrt(3)*special.ndtri(eps/(8*(k-2)))
    if center > cutoff and special.gammainc((df+1)/2, df/2*(cutoff/center)**2) < eps/4:
        return maximum
    x, w, u, v = _range_rule(max(128, 8*k))
    width = t*(8/math.sqrt(2*df))
    lower, upper = max(0., center-12), center+12
    breaks = np.unique(np.clip([lower, center, t-width, t, t+width, upper], lower, upper))
    delta = np.diff(breaks)[:, None]
    z = breaks[:-1, None] + delta*x**2
    with np.errstate(over="ignore", divide="ignore"):
        y = df*(z/q)**2
        mass = special.gammainc(df/2, y)
        logged = np.log(mass)
        small = mass < np.finfo(float).tiny
        if small.any():
            a = df/2
            power = np.log(df)+2*(np.log(z[small])-math.log(q))
            logged[small] = a*power-y[small]-special.gammaln(a+1)+np.log(special.hyp1f1(1,a+1,y[small]))
        terms = logged - z**2/2 + np.log(delta*w*2*x)
    weights = np.exp(terms-terms.max())
    active = weights > eps**1.5
    gaps = z[active, None]
    between = (special.erf((gaps+u)/2) + special.erf((gaps-u)/2))/2
    chance = np.sum(weights[active]*np.sum(v*between**(k-2), axis=1))/weights.sum()
    if not math.isfinite(chance) or chance <= 0 or not math.isfinite(maximum):
        raise ValueError("Cannot verify the range probability. Check the group sizes and outcome scale.")
    return min(0., maximum + math.log(chance))


@lru_cache(maxsize=256)
def range_critical(k, df, alpha):
    upper = -math.sqrt(2)*special.stdtrit(df, alpha/(k*(k-1)))
    return optimize.brentq(lambda q: studentized_log_tail(q, k, df)-math.log(alpha), 0., 2*upper, xtol=math.ulp(1.))


def accelerate_statsmodels_tukey() -> None:
    """A critical value costs about 58 double integrals and depends only on (k, df, alpha)."""
    from statsmodels.sandbox.stats import multicomp

    if not hasattr(multicomp.get_tukeyQcrit2, "cache_info"):
        multicomp.get_tukeyQcrit2 = lru_cache(maxsize=256)(multicomp.get_tukeyQcrit2)
    multicomp.get_tukey_pvalue = tukey_pvalue
