"""Pairwise causal direction under a linear non-Gaussian acyclic model (LiNGAM).

For two standardized variables x and y with correlation rho, the model x -> y says
y = rho x + e with e independent of x; the model y -> x says the reverse. When the
disturbances are not Gaussian the two models have different likelihoods, and the
mean log-likelihood ratio (Hyvarinen and Smith 2013, JMLR 14, section 3.1) is

    R = H(y) + H(r_x) - H(x) - H(r_y),

where r_y is the standardized residual of y on x, r_x that of x on y, and H is the
differential entropy of a unit-variance variable, approximated by the maximum-entropy
expansion (Hyvarinen 1998, NIPS 10, eq. 7) with G1 = log cosh and G2 = -exp(-u^2/2):

    H(u) = (1 + log 2 pi) / 2 - k1 (E log cosh u - gamma)^2 - k2 (E u exp(-u^2/2))^2,
    k1 = 79.047, k2 = 7.4129, gamma = 0.37457.

R > 0 favors x -> y and R < 0 favors y -> x. This is the pairwise measure of
DirectLiNGAM (python-lingam, measure "pwling"). The percentile bootstrap gives the
interval of R and the two-sided p-value of R = 0 (twice the smaller tail share,
at least one over the replication count); a direction is reported as determined only
when that interval excludes zero. Above MAX_RESAMPLE_ROWS rows each resample draws m
of the n rows and its deviation from R is scaled by sqrt(m / n) (the m-out-of-n
bootstrap, Bickel, Goetze and van Zwet 1997, valid for this smooth root-n statistic), so
the cost is bounded whatever n; the result names the method it used. Negentropy (the Gaussian entropy minus H) measures
how far each variable and residual is from Gaussian: when all are near zero the
direction is not identified, whatever the sign of R.

The computation is vectorized NumPy over two columns per replication (a handful of
passes, no per-row Python), the same footing as the sibling families in
statistical_test_*.
"""
from __future__ import annotations

import math
from itertools import combinations
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from .statistical_test_requests import TestParameter
from .statistical_test_values import StatisticalTestContractError, finite_or_none

K1, K2, GAMMA = 79.047, 7.4129, 0.37457
GAUSSIAN_ENTROPY = (1 + math.log(2 * math.pi)) / 2
MIN_ROWS = 30
MAX_COLUMNS = 8
DEFAULT_REPLICATIONS = 500
DEFAULT_SEED = 20130101
MAX_RESAMPLE_ROWS = 100_000

CAUSAL_DIRECTION_PARAMETERS = {
    "bootstrap_replications": TestParameter(
        f"Bootstrap replications for the interval of the likelihood ratio, default {DEFAULT_REPLICATIONS}.",
        "number", {"type": "integer", "minimum": 200, "maximum": 5000}),
    "seed": TestParameter(
        f"Bootstrap seed, default {DEFAULT_SEED}; the same seed and data give the same result.",
        "number", {"type": "integer", "minimum": 0}),
    "confidence_level": TestParameter(
        "Interval confidence level, default 0.95.", "number",
        {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1}),
}

ASSUMPTIONS = [
    "Each variable is a linear function of its cause plus an independent disturbance.",
    "The disturbances are not Gaussian; the closer to Gaussian, the weaker the evidence (see negentropy).",
    "No unmeasured common cause of the two variables, no feedback between them, and no selection on them.",
    "Rows are independent draws from one population.",
]


def _negentropies(columns: np.ndarray) -> np.ndarray:
    """Negentropy of each standardized column of a 2-D array (rows are observations)."""
    log_cosh = np.logaddexp(columns, -columns) - math.log(2.0)
    first = log_cosh.mean(axis=0) - GAMMA
    second = (columns * np.exp(-columns * columns / 2)).mean(axis=0)
    return K1 * first * first + K2 * second * second


def _standardized(values: np.ndarray) -> np.ndarray:
    return (values - values.mean(axis=0)) / values.std(axis=0)


def _ratio(x: np.ndarray, y: np.ndarray) -> tuple[float, float, np.ndarray]:
    """Correlation, likelihood ratio R and negentropies of x, y, r_y (on x) and r_x (on y)."""
    pair = _standardized(np.column_stack((x, y)))
    sx, sy = pair[:, 0], pair[:, 1]
    rho = float(np.mean(sx * sy))
    residuals = _standardized(np.column_stack((sy - rho * sx, sx - rho * sy)))
    negentropy = _negentropies(np.column_stack((pair, residuals)))
    ratio = float(negentropy[0] + negentropy[2] - negentropy[1] - negentropy[3])
    return rho, ratio, negentropy


def check_columns(frame: pd.DataFrame, columns: list[str]) -> None:
    if not 2 <= len(columns) <= MAX_COLUMNS:
        raise StatisticalTestContractError(
            f"causal_direction takes 2 to {MAX_COLUMNS} numeric analysis_columns (every pair is oriented); "
            f"got {len(columns)}")
    not_numeric = [column for column in columns if not pd.api.types.is_numeric_dtype(frame[column])
                   or pd.api.types.is_bool_dtype(frame[column])]
    if not_numeric:
        raise StatisticalTestContractError(
            "causal_direction orients continuous variables; not numeric: " + ", ".join(not_numeric))


def check_frame(frame: pd.DataFrame, options: dict[str, Any]) -> None:
    """Preflight on the frame of exactly the step's columns, before the person approves the plan."""
    check_columns(frame, [str(column) for column in frame.columns])


def _pair(frame: pd.DataFrame, first: str, second: str, replications: int, seed: int,
          level: float) -> dict[str, Any]:
    rows = frame.loc[:, [first, second]].apply(pd.to_numeric, errors="coerce").dropna()
    dropped = int(len(frame) - len(rows))
    x, y = rows[first].to_numpy(dtype=float), rows[second].to_numpy(dtype=float)
    n = len(rows)
    base = {"test_type": "causal_direction", "variables": [first, second], "nobs": n,
            "rows_dropped_missing": dropped, "test_id": f"causal_direction:{first}:{second}",
            "source_id": f"statistical_tests.causal_direction.{first}.{second}"}
    if n < MIN_ROWS:
        raise StatisticalTestContractError(
            f"causal_direction needs at least {MIN_ROWS} complete rows of {first} and {second}; "
            f"{n} remain after {dropped} with a missing value")
    constant = [name for name, values in ((first, x), (second, y)) if np.ptp(values) == 0]
    if constant:
        raise StatisticalTestContractError(
            "causal_direction cannot orient a constant column: " + ", ".join(constant))
    if 1 - abs(float(np.corrcoef(x, y)[0, 1])) < 1e-12:
        raise StatisticalTestContractError(
            f"causal_direction cannot orient {first} and {second}: they are an exact linear function of "
            "each other, so neither residual exists")
    rho, ratio, negentropy = _ratio(x, y)
    rng = np.random.default_rng(seed)
    size = min(n, MAX_RESAMPLE_ROWS)
    scale = math.sqrt(size / n)
    draws = np.empty(replications)
    with np.errstate(divide="ignore", invalid="ignore"):
        for index in range(replications):
            sample = rng.integers(0, n, size)
            draws[index] = ratio + scale * (_ratio(x[sample], y[sample])[1] - ratio)
    finite = draws[np.isfinite(draws)]
    if len(finite) < 0.9 * replications:
        raise StatisticalTestContractError(
            f"causal_direction cannot bootstrap {first} and {second}: {replications - len(finite)} of "
            f"{replications} resamples left a column constant; a column has too few distinct values")
    tail = (1 - level) / 2
    lower, upper = (float(value) for value in np.quantile(finite, [tail, 1 - tail]))
    share_forward = float(np.mean(finite > 0))
    p_value = max(2 * min(share_forward, 1 - share_forward), 1 / len(finite))
    forward, backward = f"{first} -> {second}", f"{second} -> {first}"
    favored = forward if ratio > 0 else backward if ratio < 0 else None
    determined = favored is not None and (lower > 0 or upper < 0)
    if determined:
        conclusion = f"{favored} is favored over the reverse at the {level:.0%} level, under the assumptions"
    elif favored:
        conclusion = (f"direction not determined at the {level:.0%} level: the estimate favors {favored}, "
                      "but the interval includes zero")
    else:
        conclusion = "direction not determined: the likelihood ratio is zero"
    dependence = stats.pearsonr(x, y)
    return {
        **base,
        "statistic": finite_or_none(ratio),
        "p_value": finite_or_none(p_value),
        "effect": {
            "likelihood_ratio": finite_or_none(ratio),
            "sign": f"positive favors {forward}; negative favors {backward}",
            "favored_direction": favored,
            "direction_determined": determined,
            "conclusion": conclusion,
            "confidence_level": level,
            "ci_lower": finite_or_none(lower),
            "ci_upper": finite_or_none(upper),
            "bootstrap": {"replications": int(len(finite)), "seed": seed, "resample_rows": size,
                          "method": ("percentile bootstrap" if size == n else
                                     f"m-out-of-n bootstrap: {size} rows per resample, deviations scaled by "
                                     f"sqrt({size}/{n})"),
                          f"share_favoring_{first}_to_{second}": finite_or_none(share_forward)},
            "dependence": {"pearson_r": finite_or_none(rho), "p_value": finite_or_none(dependence.pvalue),
                           "note": "with no dependence there is no direction to orient"},
            "negentropy": {first: finite_or_none(negentropy[0]), second: finite_or_none(negentropy[1]),
                           f"residual of {second} on {first}": finite_or_none(negentropy[2]),
                           f"residual of {first} on {second}": finite_or_none(negentropy[3]),
                           "note": "0 for a Gaussian variable; the direction is identified only through "
                                   "non-Gaussian disturbances"},
            "method": "LiNGAM pairwise likelihood ratio (Hyvarinen and Smith 2013), maximum-entropy "
                      "entropy approximation, percentile bootstrap",
        },
        "assumptions": ASSUMPTIONS,
    }


def causal_directions(frame: pd.DataFrame, columns: list[str], options: dict[str, Any]) -> list[dict[str, Any]]:
    check_columns(frame, columns)
    replications = int(options.get("bootstrap_replications") or DEFAULT_REPLICATIONS)
    seed = int(options["seed"]) if options.get("seed") is not None else DEFAULT_SEED
    level = float(options.get("confidence_level") or 0.95)
    return [_pair(frame, first, second, replications, seed, level) for first, second in combinations(columns, 2)]
