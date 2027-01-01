"""Checks on the outcome and on the fitted relationship.

`outcome_distribution` checks read the outcome on its own; `post_fit` checks
read the fitted model and may only inform inference choices (standard errors,
penalisation), never the substantive specification (design §4.3).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import math
from typing import Any

import numpy as np
from scipy import optimize, stats

from ..column_types import LOSSY, version_in_force
from ..contracts.model.result_versions import fit_policy
from ..data_v2 import all_zero_one
from .context import UNSERVED_OUTCOME, CheckContext, families_serving, public_column, served_outcome_types
from .contracts import CheckOutcome, CheckSpec, Threshold

_SEPARATION_TOLERANCE = 1e-7
_STEP = 2_000
_BLOCK = 100_000
_NEVER_FALLS = 1e-6
COMBINE = "Remove or combine the separating regressors, or combine outcome levels"
COMBINE_COUNTS = "Remove or combine the separating regressors"
PENALISE = "Use Firth's penalised likelihood, or remove or combine the separating regressors"
Rows = Callable[[np.ndarray, np.ndarray, int], tuple[np.ndarray, np.ndarray]]


def perfect_fit(context: CheckContext, spec: CheckSpec) -> CheckOutcome:
    fitted = context.fitted
    resid = getattr(fitted, "resid", None)
    y = context.outcome
    if resid is None or y is None:
        return CheckOutcome("not_checked", "The fit does not expose its residuals.")
    resid = np.asarray(resid, dtype=float)
    total = float(np.sum((y - y.mean()) ** 2))
    ssr = float(np.sum(resid**2))
    ratio = ssr / total if total > 0 else 0.0
    evidence = {"residual_sum_of_squares": ssr, "total_sum_of_squares": total, "ssr_over_tss": ratio}
    if ratio < spec.threshold("fails_below"):
        return CheckOutcome(
            "fails",
            "The model fits the data exactly: the outcome is an exact linear combination of the "
            "regressors, so there is no residual variation and standard errors, tests and "
            "intervals are not meaningful. They are not shown.",
            evidence,
            "Check whether the outcome was constructed from the regressors.",
        )
    return CheckOutcome("holds", "The residual variance is not zero.", evidence)


def _separating_direction(matrix: np.ndarray, sign: np.ndarray) -> np.ndarray | None:
    """Konis (2007): maximise sum_i s_i x_i'b subject to s_i x_i'b >= 0 and a box
    on b. A positive optimum means a separating direction exists and the MLE
    does not; the coefficients that are non-zero in it diverge. This is the
    linear program detectseparation solves, and the same reading of it."""
    signed = matrix * sign[:, None]
    rows, k = signed.shape
    solved = optimize.linprog(
        -signed.sum(axis=0), A_ub=-signed, b_ub=np.zeros(rows), bounds=[(-1.0, 1.0)] * k, method="highs",
    )
    if solved.status != 0:
        raise RuntimeError(f"linear program failed: {solved.message}")
    if -solved.fun <= _SEPARATION_TOLERANCE * rows:
        return None
    return solved.x


def separation_reason(model) -> str | None:
    """Why a binary maximum-likelihood fit failed, if the data are separated.

    Called when a logit or probit does not converge: separated data are the
    usual cause, and naming the separating regressors is the useful answer.
    """
    from types import SimpleNamespace

    from .context import design_from_fitted

    design = design_from_fitted(SimpleNamespace(model=model))
    y = np.asarray(getattr(model, "endog", []), dtype=float)
    if design is None or not len(y) or not all_zero_one(y):
        return None
    direction = _separating_direction(design.matrix, np.where(y > 0.5, 1.0, -1.0))
    if direction is None:
        return None
    involved = [public_column(name) for name, value in zip(design.column_names, direction) if abs(value) > 1e-6]
    return (
        f"the outcome is separated by {', '.join(involved)}, so maximum-likelihood estimates do not "
        "exist. Use Firth's penalised likelihood, or remove or combine the separating regressors"
    )


class NoFiniteEstimates(ValueError):
    """The data cannot identify a unique finite coefficient vector."""


def binary_rows(design: np.ndarray, codes: np.ndarray, levels: int) -> tuple[np.ndarray, np.ndarray]:
    """The predictor of the outcome that happened, and the observation of each row. Codes are 0 and 1."""
    return design * np.where(codes == 1, 1.0, -1.0)[:, None], np.arange(len(design))


def ordered_rows(design: np.ndarray, codes: np.ndarray, levels: int) -> tuple[np.ndarray, np.ndarray]:
    """The cut point above an observation's level may only move away upward, and the one below only downward."""
    cuts = np.eye(levels - 1)
    above, below = np.flatnonzero(codes < levels - 1), np.flatnonzero(codes > 0)
    rows = np.vstack([np.hstack([-design[above], cuts[codes[above]]]), np.hstack([design[below], -cuts[codes[below] - 1]])])
    return rows, np.concatenate([above, below])


def nominal_rows(design: np.ndarray, codes: np.ndarray, levels: int) -> tuple[np.ndarray, np.ndarray]:
    """The predictor of an observation's level minus that of each other level. Level 0 is the reference, at zero."""
    rows = np.zeros((levels - 1, len(design), levels, design.shape[1]))
    at = np.arange(len(design))
    for step in range(1, levels):
        rows[step - 1, at, codes] = design
        rows[step - 1, at, (codes + step) % levels] = -design
    return rows[:, :, 1:].reshape((levels - 1) * len(design), -1), np.tile(at, levels - 1)


def floor_rows(design: np.ndarray, codes: np.ndarray, levels: int) -> tuple[np.ndarray, np.ndarray]:
    """A count at its lowest possible value (code 0) may only be predicted lower. Any other count holds its predictor."""
    above = np.flatnonzero(codes)
    return np.vstack([-design, design[above]]), np.concatenate([np.arange(len(design)), above])


def separating_columns(rows_of: Rows, design: np.ndarray, codes: np.ndarray, levels: int = 2) -> list[int] | None:
    """The regressors in ``design`` whose coefficients have no finite estimate; None when every estimate exists.

    Estimates do not exist when some direction of the coefficients never lowers the likelihood of any observation and
    raises that of at least one (Albert and Anderson 1984): the likelihood then grows without end along it, and an
    optimiser reports wherever it stopped. An observation's likelihood never falls along a direction exactly when
    certain linear predictors do not fall. ``rows_of`` lists those, and a linear program (Konis 2007) looks for the
    direction. One direction need not move every coefficient that some direction moves, so each regressor it leaves
    still is tried on its own, unless the regressors are collinear and could move without changing any prediction.
    """
    has_cut_points = rows_of is ordered_rows
    design = np.asarray(design, dtype=float)
    codes = np.asarray(codes, dtype=np.intp)
    held = codes > 0 if rows_of is floor_rows else None
    if held is not None and _clearly_independent(_products(design[held])):
        return None
    design = comparable_design(design, has_cut_points)
    if held is not None and _clearly_independent(_products(design[held])):
        return None
    width = design.shape[1]
    gain, count = 0.0, 0
    for block in _blocks(design):
        rows, _ = rows_of(design[block], codes[block], levels)
        gain, count = gain + rows.sum(axis=0), count + len(rows)
    found = _direction(rows_of, design, codes, levels, gain, _SEPARATION_TOLERANCE * count)
    if found is None:
        return None
    regressors = np.ptp(design, axis=0) > 0

    def moved(direction: np.ndarray) -> np.ndarray:
        slopes = direction[:width] if has_cut_points else direction.reshape(-1, width)
        return regressors & (np.abs(np.atleast_2d(slopes)).max(axis=0) > _NEVER_FALLS)

    named = moved(found)
    told_apart = design[:, design.any(axis=0)]
    if np.linalg.matrix_rank(told_apart) == told_apart.shape[1]:
        for at in range(len(found) - (levels - 1 if has_cut_points else 0)):
            for sign in (1.0, -1.0):
                if regressors[at % width] and not named[at % width]:
                    alone = sign * (np.arange(len(found)) == at)
                    other = _direction(rows_of, design, codes, levels, alone, _NEVER_FALLS)
                    named = named if other is None else named | moved(other)
    return np.flatnonzero(named).tolist()


def _direction(rows_of: Rows, design: np.ndarray, codes: np.ndarray, levels: int, objective: np.ndarray,
               least: float) -> np.ndarray | None:
    """The direction in the unit box that never lowers a likelihood and has the most ``objective``, if above ``least``.

    The program starts from some of the observations and adds those its answer fails, until it fails none. Fewer
    constraints only allow more, so finding no direction for some of the observations settles it for all of them.
    """
    chosen = np.unique(np.linspace(0, len(design) - 1, min(_STEP, len(design))).astype(np.intp))
    while True:
        rows, _ = rows_of(design[chosen], codes[chosen], levels)
        solved = optimize.linprog(-objective, A_ub=-rows, b_ub=np.zeros(len(rows)), bounds=(-1.0, 1.0), method="highs")
        if solved.status != 0:
            raise RuntimeError(f"The linear program for separation failed: {solved.message}")
        if -solved.fun <= least:
            return None
        failing = np.setdiff1d(_failing(rows_of, design, codes, levels, solved.x), chosen)
        if not len(failing):
            return solved.x
        chosen = np.union1d(chosen, failing[np.linspace(0, len(failing) - 1, min(_STEP, len(failing))).astype(np.intp)])


def _blocks(design: np.ndarray) -> list[slice]:
    return [slice(start, start + _BLOCK) for start in range(0, len(design), _BLOCK)]


def _failing(rows_of: Rows, design: np.ndarray, codes: np.ndarray, levels: int,
             direction: np.ndarray) -> np.ndarray:
    found = []
    for block in _blocks(design):
        rows, owner = rows_of(design[block], codes[block], levels)
        found.append(block.start + owner[rows @ direction < -_NEVER_FALLS])
    return np.unique(np.concatenate(found))


def comparable_design(design: np.ndarray, has_cut_points: bool) -> np.ndarray:
    """The same design with columns of size one. A constant or the cut points take up a shift, so nothing else changes.

    Differences from the first row are exact for nearby values, so a small variation around a large value is kept.
    """
    shifted = design - design[0]
    constant = ~shifted.any(axis=0)
    if has_cut_points or (constant & (design[0] != 0)).any():
        design = np.where(constant & (not has_cut_points), np.sign(design[0]), shifted)
    size = np.abs(design).max(axis=0)
    return design / np.where(size > 0, size, 1.0)


def _products(design: np.ndarray) -> np.ndarray:
    return design.T @ design


def _clearly_independent(products: np.ndarray) -> bool:
    """Whether columns with these products are far from collinear. False leaves the question open."""
    sizes = np.linalg.eigvalsh(products)
    return bool(sizes[0] > 1e-10 * sizes[-1])


def clearly_independent(design: np.ndarray) -> bool:
    with np.errstate(over="ignore", invalid="ignore"):
        products = _products(design)
    return bool(np.isfinite(products).all() and _clearly_independent(products))


def undefined_among(design: np.ndarray) -> Callable[[np.ndarray], list[int]]:
    """``undefined_columns`` for many selections of the rows of one design, which is prepared once."""
    prepared = comparable_design(design, False) if len(design) else design
    whole = _products(prepared)

    def among(kept: np.ndarray) -> list[int]:
        few_left_out = 2 * np.count_nonzero(kept) > len(kept)
        products = whole - _products(prepared[~kept]) if few_left_out else _products(prepared[kept])
        return [] if _clearly_independent(products) else undefined_columns(design[kept])

    return among


def undefined_columns(design: np.ndarray, *, has_cut_points: bool = False) -> list[int]:
    """The columns whose coefficients have no unique value: moving them together changes no prediction.

    A constant that only takes up the shift of the others is not among them.
    """
    rows, width = design.shape
    if not rows:
        return list(range(width))
    design = comparable_design(design, has_cut_points)
    if has_cut_points and width and _clearly_independent(_products(design)):
        return []
    _, sizes, directions = np.linalg.svd(np.vstack([design, np.zeros((max(width - rows, 0), width))]), full_matrices=False)
    free = directions[sizes <= sizes[0] * max(rows, width) * np.finfo(float).eps]
    return np.flatnonzero((np.abs(free) > _NEVER_FALLS).any(axis=0)).tolist()


def _weakest_death(scores, left, right):
    """Argmin of the event score over each subject's (entry, exit] range, in linear space."""
    index = np.arange(len(scores))
    if not left.any():
        prefix = np.minimum.accumulate(scores)
        return np.maximum.accumulate(np.where(scores == prefix, index, 0))[right - 1]

    def weaker(a, b):
        return np.where(scores[a] < scores[b], a, b)

    widths = right - left
    result = np.empty_like(left)
    step = 1
    while True:
        use = (widths >= step) & (widths < 2 * step)
        result[use] = weaker(index[left[use]], index[right[use] - step])
        if widths.max() < 2 * step:
            return result
        index = weaker(index[:-step], index[step:])
        step *= 2


def require_risk_overlap(design, names, times, status, entry):
    """Check Cox risk-set contrasts without materializing all subject-by-death pairs.

    Every failure must score at least as high as each subject at risk, with at least
    one strict gain for monotone likelihood. A participant spans all the adjacent
    failures in its risk interval. Their differences and one endpoint comparison
    per subject therefore span the full contrast space, including tied deaths.
    """
    events = np.flatnonzero(status)
    events = events[np.argsort(times[events])]
    axis = times[events]
    right = np.searchsorted(axis, times, side="right")
    left = np.searchsorted(axis, entry, side="right") if entry is not None else np.zeros_like(right)
    used = left < right
    values = comparable_design(np.asarray(design, dtype=float), True)
    failures, people = values[events], values[used]
    left, right = left[used], right[used]
    counts = np.bincount(left, minlength=len(axis)+1) - np.bincount(right, minlength=len(axis)+1)
    at_risk = counts.cumsum()[:-1]
    bridged = at_risk[:-1] > np.bincount(right, minlength=len(axis)+1)[1:-1]
    contrasts = failures[left] - people
    if not clearly_independent(contrasts):
        span = np.vstack([contrasts, np.diff(failures, axis=0)[bridged]])
        undefined = undefined_columns(np.vstack([span, np.zeros(span.shape[1])]))
        if undefined:
            raise NoFiniteEstimates(f"No independent variation within risk sets for "
                                    f"{', '.join(names[i] for i in undefined)}. Check entry times and remove "
                                    "redundant predictors or supply observations with overlapping risks.")
    gain = at_risk @ failures - (right - left) @ people
    size = np.max(np.abs(gain))
    if size == 0:
        return
    sample = np.linspace(0, len(left)-1, min(len(left), _STEP), dtype=int)
    cuts = np.vstack([contrasts[sample], failures[right[sample]-1] - people[sample]])
    refusal = (f"Cannot verify risk-set overlap for {', '.join(names)}. "
               "Check entry and event times and independent variation among subjects at risk.")
    while True:
        solved = optimize.linprog(-gain / size, A_ub=-cuts, b_ub=np.zeros(len(cuts)),
                                  bounds=(-1., 1.), method="highs",
                                  options={"primal_feasibility_tolerance": 1e-10,
                                           "dual_feasibility_tolerance": 1e-10})
        if not solved.success:
            raise NoFiniteEstimates(refusal)
        if -solved.fun <= 1e-10:
            return
        scores = failures @ solved.x
        worst = _weakest_death(scores, left, right)
        difference = scores[worst] - people @ solved.x
        violated = np.flatnonzero(difference < -1e-10)
        if not len(violated):
            if difference.min() < -1e-12:
                raise NoFiniteEstimates(refusal)
            terms = [name for name, weight in zip(names, solved.x) if abs(weight) > _NEVER_FALLS]
            raise NoFiniteEstimates(
                f"Monotone likelihood in the risk sets for {', '.join(terms)}. "
                "No finite Cox estimate exists. Check entry times and overlap, remove separating "
                "predictors or use a penalized survival model.")
        chosen = violated[np.linspace(0, len(violated)-1, min(len(violated), _STEP), dtype=int)]
        if len(cuts) > 8 * (len(people) + _STEP):
            raise NoFiniteEstimates(refusal)
        cuts = np.vstack([cuts, failures[worst[chosen]] - people[chosen]])


def refuse_separated(label: str, rows_of: Rows, design: np.ndarray, names: Sequence[str], codes: np.ndarray,
                     levels: int = 2, *, remedy: str = COMBINE) -> None:
    """Raise when the estimates do not exist, naming the regressors whose coefficients have no finite value.

    Fits saved under the first rule are rerun as they were, and unusable values are left for the fit to report.
    """
    design = np.asarray(design, dtype=float)
    if version_in_force() == LOSSY or not len(design) or not np.isfinite(design).all():
        return
    columns = separating_columns(rows_of, design, codes, levels)
    if columns is not None:
        involved = ", ".join(names[at] for at in columns) or "the constant"
        raise NoFiniteEstimates(f"{label} cannot be estimated: the outcome is separated by {involved}, so "
                                f"maximum-likelihood estimates do not exist. {remedy}.")


def refuse_separated_binary(label: str, outcome: np.ndarray, design: np.ndarray, names: Sequence[str]) -> None:
    """The check on a 0/1 outcome; proportions and other responses are left to their fit."""
    if outcome.ndim == 1 and len(outcome) and all_zero_one(outcome):
        refuse_separated(label, binary_rows, design, names, outcome, remedy=PENALISE)


def refuse_separated_counts(label: str, outcome: np.ndarray, design: np.ndarray, names: Sequence[str]) -> None:
    """The check on an outcome of zero or more, where an observation of zero always prefers a lower prediction."""
    if version_in_force() == LOSSY or outcome.ndim != 1 or not len(outcome) or not (outcome >= 0).all():
        return
    if not outcome.any():
        raise NoFiniteEstimates(f"{label} cannot be estimated: every value of the outcome is zero.")
    refuse_separated(label, floor_rows, design, names, outcome > 0, remedy=COMBINE_COUNTS)


def require_identifiable(label: str, model: Any) -> None:
    if fit_policy() < 5:
        return
    design = np.asarray(model.exog, dtype=float)
    if not design.size:
        return
    if not clearly_independent(design):
        columns = undefined_columns(design)
        if columns:
            names = ", ".join(public_column(model.exog_names[i]) for i in columns)
            raise NoFiniteEstimates(f"{label} has collinear terms on {len(design):,} complete rows: {names}. "
                                    "Their coefficients cannot be estimated separately. Remove a redundant term "
                                    "or combine overlapping categories.")


def refuse_separated_model(label: str, model: Any, check: Callable[..., None] = refuse_separated_binary) -> None:
    """The same check on a statsmodels model, of a binary outcome unless ``check`` says otherwise."""
    outcome = np.asarray(getattr(model, "endog", []))
    if len(outcome):
        require_identifiable(label, model)
        check(label, outcome, model.exog, [public_column(name) for name in model.exog_names])


def separation(context: CheckContext, spec: CheckSpec) -> CheckOutcome:
    design = context.design
    y = context.outcome
    if design is None or y is None:
        return CheckOutcome("not_checked", "The fit does not expose its design matrix and outcome.")
    if not all_zero_one(y):
        return CheckOutcome("not_checked", "Separation is checked for 0/1 outcomes.")
    sign = np.where(y > 0.5, 1.0, -1.0)
    direction = _separating_direction(design.matrix, sign)
    names = [public_column(name) for name in design.column_names]
    infinite_terms = (
        sorted(f"{names[j]} ({'+' if value > 0 else '-'}inf)" for j, value in enumerate(direction)
               if abs(value) > 1e-6)
        if direction is not None else []
    )
    evidence = {"separated": direction is not None, "infinite_estimates": infinite_terms}
    if direction is not None:
        return CheckOutcome(
            "fails",
            "The outcome is (quasi-)completely separated by the regressors, so maximum-likelihood "
            f"estimates do not exist: {', '.join(infinite_terms) or 'some coefficients'} diverge. "
            "The reported coefficients and standard errors are artefacts of where the optimiser stopped.",
            evidence,
            "Use Firth's penalised likelihood, or remove or combine the separating regressors.",
        )
    return CheckOutcome("holds", "No separation: the maximum-likelihood estimates exist.", evidence)


def events_per_variable(context: CheckContext, spec: CheckSpec) -> CheckOutcome:
    y = context.outcome
    design = context.design
    if y is None or design is None:
        return CheckOutcome("not_checked", "The fit does not expose its outcome and design.")
    events = int(np.sum(y > 0.5))
    minority = min(events, len(y) - events)
    parameters = len(design.regressor_columns)
    if parameters == 0:
        return CheckOutcome("not_applicable", "The model has no regressors.")
    epv = minority / parameters
    evidence = {"events_in_smaller_class": minority, "regressor_parameters": parameters, "events_per_variable": round(epv, 2)}
    if epv < spec.threshold("caution_below"):
        return CheckOutcome(
            "caution",
            f"{minority} events in the smaller outcome class for {parameters} regressor parameters "
            f"({epv:.1f} per parameter); estimates may be biased and unstable. The rule of ten is a "
            "rough guide, not a guarantee.",
            evidence,
            "Reduce the number of parameters, or use penalised estimation.",
        )
    return CheckOutcome("holds", f"{epv:.1f} events per regressor parameter.", evidence)


def cluster_count(context: CheckContext, spec: CheckSpec) -> CheckOutcome:
    clusters = (context.kernel or {}).get("n_clusters")
    if not isinstance(clusters, int):
        return CheckOutcome("not_checked", "The fit does not record its number of clusters.")
    evidence = {"clusters": clusters}
    if clusters < spec.threshold("severe_below"):
        return CheckOutcome(
            "caution",
            f"Only {clusters} clusters: with this few, cluster-robust standard errors are unreliable even "
            "with the t(G - 1) reference distribution, and tests can reject far too often.",
            evidence,
            "Use the wild cluster bootstrap (Cameron, Gelbach & Miller 2008) for inference; Workbench "
            "does not offer it yet, so treat these p-values and intervals as optimistic.",
        )
    if clusters < spec.threshold("caution_below"):
        return CheckOutcome(
            "caution",
            f"Only {clusters} clusters: cluster-robust standard errors rely on many clusters and tend "
            "to be too small with few, even with the t(G - 1) reference distribution.",
            evidence,
            "Consider the wild cluster bootstrap for inference.",
        )
    return CheckOutcome("holds", f"{clusters} clusters.", evidence)


def heteroskedasticity(context: CheckContext, spec: CheckSpec) -> CheckOutcome:
    fitted = context.fitted
    resid = getattr(fitted, "resid", None)
    design = context.design
    if resid is None or design is None:
        return CheckOutcome("not_checked", "The fit does not expose its residuals and design.")
    from statsmodels.stats.diagnostic import het_breuschpagan

    statistic, p_value, _, _ = het_breuschpagan(np.asarray(resid, dtype=float), design.matrix)
    estimator = (context.kernel or {}).get("covariance_estimator")
    evidence = {"breusch_pagan_lm": float(statistic), "p_value": float(p_value), "covariance_estimator": estimator}
    if p_value < spec.threshold("alpha"):
        if estimator in {"HC1", "HC3", "cluster"}:
            return CheckOutcome(
                "holds",
                f"The residual variance depends on the regressors (Breusch-Pagan p = {p_value:.3g}); "
                "the robust standard errors in use account for it.",
                evidence,
            )
        return CheckOutcome(
            "caution",
            f"The residual variance depends on the regressors (Breusch-Pagan p = {p_value:.3g}); "
            "conventional standard errors are not reliable.",
            evidence,
            "Use robust (HC3) standard errors.",
        )
    return CheckOutcome("holds", f"No evidence of heteroskedasticity (Breusch-Pagan p = {p_value:.3g}).", evidence)


def overdispersion(context: CheckContext, spec: CheckSpec) -> CheckOutcome:
    """Cameron & Trivedi (1990): regress ((y - mu)^2 - y) / mu on mu without an
    intercept; a positive slope means variance above the mean."""
    fitted = context.fitted
    y = context.outcome
    if fitted is None or y is None or not hasattr(fitted, "predict"):
        return CheckOutcome("not_checked", "The fit does not expose its predicted means.")
    mu = np.asarray(fitted.predict(), dtype=float)
    response = ((y - mu) ** 2 - y) / mu
    slope = float(np.sum(response * mu) / np.sum(mu**2))
    residual = response - slope * mu
    df = len(y) - 1
    se = math.sqrt(float(np.sum(residual**2)) / df / float(np.sum(mu**2)))
    t = slope / se
    p_value = float(stats.t.sf(t, df))
    pearson = float(np.sum((y - mu) ** 2 / mu) / max(len(y) - design_size(context), 1))
    evidence = {"alpha": slope, "t": t, "p_value": p_value, "pearson_ratio": pearson}
    if p_value < spec.threshold("alpha") and slope > 0:
        return CheckOutcome(
            "caution",
            f"The outcome varies more than the model allows (overdispersion, Cameron-Trivedi p = {p_value:.3g}); "
            "its standard errors are too small.",
            evidence,
            "Use a negative binomial model, or robust standard errors.",
        )
    return CheckOutcome("holds", f"No evidence of overdispersion (Cameron-Trivedi p = {p_value:.3g}).", evidence)


def outcome_type_served(context: CheckContext, spec: CheckSpec) -> CheckOutcome:
    """The run detected an outcome type the fitted family is not declared for."""
    from ..engine.registry import DEFAULT_BY_Y_TYPE

    outcome_type = str(context.facts["outcome_type"])
    served = served_outcome_types(context.model_type, context.model_id) or ()
    alternatives = families_serving(outcome_type)
    evidence: dict[str, Any] = {"outcome_type": outcome_type, "family": context.model_type, "family_serves": list(served),
                                "families_serving_outcome_type": list(alternatives),
                                "default_family_for_outcome_type": DEFAULT_BY_Y_TYPE.get(outcome_type)}
    summary = (f"The outcome is {outcome_type}, and {context.model_type} is declared for "
               f"{', '.join(served)} outcomes. Families declared for {outcome_type} outcomes: {', '.join(alternatives)}.")
    fitted_values = getattr(context.fitted, "fittedvalues", None)
    if outcome_type == "binary" and fitted_values is not None:
        values = np.asarray(fitted_values, dtype=float)
        outside = int(np.sum((values < 0) | (values > 1)))
        evidence |= {"fitted_values": int(values.size), "fitted_outside_unit_interval": outside}
        summary += (f" Fitted as a linear probability model: its coefficients are changes in probability, and "
                    f"{outside} of {values.size} fitted values fall outside [0, 1].")
    return CheckOutcome("caution", summary, evidence,
                        f"Fit a family declared for {outcome_type} outcomes, or state why this one answers the question.")


def design_size(context: CheckContext) -> int:
    return context.design.matrix.shape[1] if context.design is not None else 0


PERFECT_FIT = CheckSpec(
    check_id="fit.perfect",
    title="Perfect fit",
    requires=frozenset({"method.least_squares", "design.linear_predictor"}),
    blinding="post_fit",
    thresholds=(
        Threshold("fails_below", 1e-10, "residual sum of squares below 1e-10 of the total sum of squares",
                  "numerical criterion; cf. R summary.lm's 'essentially perfect fit' warning"),
    ),
    run=perfect_fit,
    suppresses_inference=True,
)

SEPARATION = CheckSpec(
    check_id="fit.separation",
    title="Separation",
    requires=frozenset({"outcome.binary", "method.maximum_likelihood", "design.linear_predictor"}),
    blinding="post_fit",
    thresholds=(
        Threshold("exists", 1.0, "any separating direction found by the linear program",
                  "Konis (2007), Linear programming algorithms for detecting separated data in binary logistic regression models, DPhil, Oxford; Albert & Anderson (1984)"),
    ),
    run=separation,
    max_cells=20_000_000,
    suppresses_inference=True,
)

EVENTS_PER_VARIABLE = CheckSpec(
    check_id="outcome.events_per_variable",
    title="Events per variable",
    requires=frozenset({"outcome.binary", "design.linear_predictor"}),
    blinding="outcome_distribution",
    thresholds=(
        Threshold("caution_below", 10.0, "fewer than 10 events of the smaller class per regressor parameter",
                  "Peduzzi et al. (1996), J Clin Epidemiol 49(12); van Smeden et al. (2016), BMC Med Res Methodol 16:163 on its limits"),
    ),
    run=events_per_variable,
)

CLUSTER_COUNT = CheckSpec(
    check_id="vce.cluster_count",
    title="Number of clusters",
    requires=frozenset({"vce.cluster"}),
    blinding="design",
    thresholds=(
        # The single source for the cluster-count threshold (v1.8.11; the
        # analysis loop's policy reads it from here).
        Threshold("caution_below", 30.0, "fewer than 30 clusters",
                  "Cameron & Miller (2015), Journal of Human Resources 50(2), section VI"),
        Threshold("severe_below", 10.0, "fewer than 10 clusters; the wild cluster bootstrap is recommended",
                  "Cameron, Gelbach & Miller (2008), REStat 90(3)"),
    ),
    run=cluster_count,
)

HETEROSKEDASTICITY = CheckSpec(
    check_id="fit.heteroskedasticity",
    title="Heteroskedasticity (Breusch-Pagan)",
    requires=frozenset({"method.least_squares", "design.linear_predictor"}),
    blinding="post_fit",
    thresholds=(Threshold("alpha", 0.05, "Breusch-Pagan p below 0.05", "Breusch & Pagan (1979), Econometrica 47(5)"),),
    run=heteroskedasticity,
)

OUTCOME_TYPE_SERVED = CheckSpec(
    check_id="outcome.type_served",
    title="Outcome type and model family",
    requires=frozenset({UNSERVED_OUTCOME}),
    blinding="outcome_distribution",
    thresholds=(
        Threshold("fitted_outside_unit_interval", 0.0,
                  "for a binary outcome, the number of fitted probabilities outside [0, 1] (reported, not a cutoff)",
                  "Horrace & Oaxaca (2006), Economics Letters 90(3), on linear probability model bias"),
    ),
    run=outcome_type_served,
)

OVERDISPERSION = CheckSpec(
    check_id="fit.overdispersion",
    title="Overdispersion (Cameron-Trivedi)",
    requires=frozenset({"outcome.count", "dispersion.fixed"}),
    blinding="post_fit",
    thresholds=(Threshold("alpha", 0.05, "one-sided p below 0.05", "Cameron & Trivedi (1990), J Econometrics 46(3)"),),
    run=overdispersion,
)
