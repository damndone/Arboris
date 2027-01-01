"""Replicate weight construction — the general variance channel.

This is what makes the engine work for estimators Taylor linearization cannot
touch: it never needs an influence function, because it simply re-runs the whole
estimator under each set of weights.  Quantile regression, panel fixed effects,
DID and anything an agent writes in the sandbox all reach a design-based variance
through here.

It is also not optional in practice.  NHANES, CPS and similar surveys publish
replicate weights and name them as the recommended variance method, so a system
without this channel cannot follow the publisher's own instructions.
"""

from __future__ import annotations

from collections.abc import Iterable

import numpy as np
import pandas as pd

from ..contracts.model.result_versions import fit_policy
from ..data_v2 import stable_groups, sylvester_weights
from .design import SurveyDesign
from .errors import SurveyEngineError


ReplicateColumns = tuple[Iterable[np.ndarray], list[float]]

BOOTSTRAP_REPLICATES = 2000
"""A bootstrap standard error has a random error of its own, about 1.7% with 2,000 replicates and 3.5% with 500."""
BOOTSTRAP_SEED = 20260805
"""Fixed so that a rerun gives the same numbers. The result records it."""


def build_replicates(
    design: SurveyDesign, replicate_type: str | None
) -> tuple[np.ndarray, list[float]]:
    """Return (n_obs x n_replicates) weights and the per-replicate scale factors."""
    if (replicate_type or design.replicate_type) == "provided":
        return _provided(design)
    columns, scales = replicate_columns(design, replicate_type)
    matrix = np.empty((design.n_obs, len(scales)), dtype=float)
    for destination, column in zip(matrix.T, columns, strict=True):
        destination[:] = column
    return matrix, scales


def replicate_columns(design: SurveyDesign, replicate_type: str | None) -> ReplicateColumns:
    """Yield weights in the original replicate order without retaining the whole matrix."""
    kind = replicate_type or design.replicate_type
    if kind is None:
        raise SurveyEngineError(
            "SURVEY_REPLICATE_TYPE_REQUIRED",
            "the replicate channel needs a replicate_type",
        )
    if kind == "provided":
        weights, scales = _provided(design)
        return weights.T, scales
    if kind == "jackknife":
        return _jackknife(design)
    if kind == "brr":
        return _brr(design)
    if kind == "bootstrap":
        return _bootstrap(design)
    raise SurveyEngineError("SURVEY_REPLICATE_TYPE_INVALID", kind)


def _psu_index(design: SurveyDesign):
    strata = design._stratum_key.to_numpy()
    if design.psu is None:
        return {str(key): (rows, rows) for key, rows in stable_groups(strata)}
    psu = design._psu_key.to_numpy()
    positions = dict(stable_groups(psu))
    empty = np.empty(0, dtype=np.intp)
    return {str(key): (rows, [empty if pd.isna(pid) else positions[pid] for pid in pd.unique(psu[rows])])
            for key, rows in stable_groups(strata)}


def _provided(design: SurveyDesign) -> tuple[np.ndarray, list[float]]:
    columns = design.replicate_weight_columns
    missing = [c for c in columns if c not in design.frame.columns]
    if missing:
        raise SurveyEngineError(
            "SURVEY_REPLICATE_WEIGHTS_MISSING", f"missing columns: {', '.join(missing)}"
        )
    if fit_policy() >= 2:
        for name in columns:
            design.check_weights(name, replicate=True)
    weights = design.frame[columns].to_numpy(dtype=float)
    # Published replicate weights are combined weights (the sampling weight is
    # already folded in), which is the NHANES/CPS convention.
    scales = [1.0 / weights.shape[1]] * weights.shape[1]
    return weights, scales


def _jackknife(design: SurveyDesign) -> ReplicateColumns:
    """Stratified delete-one-PSU jackknife (R's JKn).

    Dropping PSU i in stratum h reweights the remaining PSUs of that stratum by
    n_h/(n_h-1); the replicate carries scale (n_h-1)/n_h.
    """
    groups = _psu_index(design)
    base = design.weights
    scales: list[float] = []
    if not groups:
        raise ValueError("the jackknife needs at least one stratum")
    for stratum, (_, units) in groups.items():
        n_h = len(units)
        if n_h < 2:
            raise SurveyEngineError(
                "SURVEY_LONELY_PSU",
                f"stratum {stratum!r} has a single PSU; the jackknife needs at least two",
                strata=[stratum],
            )
        scales.extend([(n_h - 1) / n_h] * n_h)

    def columns():
        for rows, units in groups.values():
            n_h = len(units)
            for dropped in units:
                w = base.copy()
                w[rows] *= n_h / (n_h - 1)
                w[dropped] = 0.0
                yield w

    return columns(), scales


def _brr(design: SurveyDesign) -> ReplicateColumns:
    """Balanced repeated replication over a Hadamard design.

    Requires exactly two PSUs per stratum -- that is the definition, not a
    limitation we chose, and a design that does not satisfy it must be told so
    rather than quietly handed a different method.
    """
    groups = _psu_index(design)
    bad = {h: len(units) for h, (_, units) in groups.items() if len(units) != 2}
    if bad:
        raise SurveyEngineError(
            "SURVEY_BRR_REQUIRES_TWO_PSU_PER_STRATUM",
            f"strata with other than two PSUs: {sorted(bad)}",
            strata=sorted(bad),
        )

    pairs = [groups[key][1] for key in sorted(groups)]
    n_strata = len(pairs)
    base = design.weights
    matrix = None

    # BRR is NOT uniquely defined: the estimate depends on which balanced set of
    # half-samples is used.  Measured on the committed fixture, R returns
    # 1.62518598 from its 12-replicate matrix and 1.70845732 from a 20-replicate
    # one, and a 16-replicate Sylvester matrix gives a third value -- all valid.
    # So the balanced set is part of the specification, not an implementation
    # detail, and a BRR standard error reported without naming its set is
    # under-specified.  Callers may supply one; otherwise a Sylvester matrix is
    # built and recorded on the result.
    if design.hadamard_matrix is not None:
        matrix = np.asarray(design.hadamard_matrix, dtype=int)
        if matrix.shape[0] < n_strata + 1 or matrix.shape[1] < n_strata + 1:
            raise SurveyEngineError(
                "SURVEY_BRR_HADAMARD_TOO_SMALL",
                f"a {matrix.shape} matrix cannot balance {n_strata} strata",
            )
        order = matrix.shape[0]
    else:
        order = 1 << n_strata.bit_length()
        streamed = sylvester_weights(base, pairs, order)
        if streamed is not None:
            return streamed, [1.0 / order] * order

    def columns():
        for row in range(order):
            w = base.copy()
            for col, (first, second) in enumerate(pairs, 1):
                positive = matrix[row, col] > 0 if matrix is not None else (row & col).bit_count() % 2 == 0
                keep, drop = (first, second) if positive else (second, first)
                w[keep] *= 2.0
                w[drop] = 0.0
            yield w

    return columns(), [1.0 / order] * order


def _bootstrap(design: SurveyDesign) -> ReplicateColumns:
    """Draw n_h - 1 of the n_h PSUs of each stratum with replacement (Rao and Wu 1988; R's subbootstrap).

    A PSU drawn r times carries r * n_h / (n_h - 1) times its weight, so none is negative and the weights keep their
    expected value. Named PSUs are drawn in the order of their names, so the order of the rows does not matter.
    """
    design.refuse_missing_values()
    groups = _psu_index(design)
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    base = design.weights
    names = design.frame[design.psu].to_numpy() if design.psu is not None else None
    if fit_policy() < 7:
        names = design._psu_key.to_numpy()

    def order(rows):
        value = names[rows[0]]
        return str(value), type(value).__name__

    strata = []
    for stratum in sorted(groups):
        _, units = groups[stratum]
        if len(units) < 2:
            raise SurveyEngineError(
                "SURVEY_LONELY_PSU",
                f"stratum {stratum!r} has a single PSU; the bootstrap needs at least two",
                strata=[stratum],
            )
        strata.append(units if isinstance(units, np.ndarray) else sorted(units, key=order))

    def columns():
        for _ in range(BOOTSTRAP_REPLICATES):
            w = np.zeros_like(base)
            for units in strata:
                n_h = len(units)
                counts = np.bincount(rng.integers(n_h, size=n_h - 1), minlength=n_h)
                factor = counts * (n_h / (n_h - 1))
                if isinstance(units, np.ndarray):
                    w[units] = base[units] * factor
                else:
                    for rows, f in zip(units, factor, strict=True):
                        w[rows] = base[rows] * f
            yield w

    return columns(), [1.0 / BOOTSTRAP_REPLICATES] * BOOTSTRAP_REPLICATES
