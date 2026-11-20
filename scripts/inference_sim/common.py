"""Common outputs and seeded streams for the inference simulation only."""

import numpy as np
from scipy.stats import norm, t

FIELDS = ("estimate", "se", "stat_true", "stat_false", "critical", "diagnostic", "refusal")
REASONS = {1: "undefined_statistic", 2: "dispersion_boundary",
           3: "nonidentified_or_nonconverged_fit", 4: "invalid_bootstrap_studentizer"}
Z95 = norm.ppf(.975)


def record(estimate, se, stat_true, stat_false, critical, diagnostic=np.nan, refusal=0):
    arrays = np.broadcast_arrays(*[np.asarray(x, dtype=float) for x in
                                   (estimate, se, stat_true, stat_false, critical, diagnostic, refusal)])
    data = np.column_stack(arrays)
    undefined = ~np.isfinite(data[:, 2:4]).all(axis=1) | np.isnan(data[:, 4]) | (data[:, 4] <= 0)
    data[(data[:, 6] == 0) & undefined, 6] = 1
    return data


def wald(estimate, se, delta, df=np.inf, diagnostic=None, refusal=0):
    critical = Z95 if np.ndim(df) == 0 and np.isposinf(df) else t.ppf(.975, df)
    safe_se = np.where(np.asarray(se) > 0, se, np.nan)
    return record(estimate, se, abs(estimate) / safe_se, abs(estimate + delta) / safe_se,
                  critical, df if diagnostic is None else diagnostic, refusal)


def generator(seed, block, stream, pilot):
    namespace = seed + (2**40 if pilot else 0)
    return np.random.Generator(np.random.Philox(np.random.SeedSequence([namespace, block, stream])))


def standardize(x):
    centered = x - np.mean(x)
    return centered / np.sqrt(np.mean(centered**2))


def normalize_sd(sd):
    return sd / np.sqrt(np.mean(sd**2))
