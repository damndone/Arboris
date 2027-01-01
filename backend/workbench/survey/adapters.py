"""Turning a declared model family into something the engine can drive.

There is exactly one adapter here and it is shared.  A family opts in by
declaring the capabilities its fit provides; nothing in this module or in the
engine asks which family it is.  That is what keeps the promise that a new
family costs one declaration -- if adding a family ever required editing this
file, the enumeration matrix would be back, just moved.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np
import pandas as pd

from ..checks.fit_checks import refuse_separated_binary, refuse_separated_counts, undefined_among
from ..column_types import LOSSY, version_in_force
from ..contracts.model.term_names import require_unique_terms
from .design import SurveyDesign
from .errors import SurveyEngineError
from .estimator import EstimatorSpec

#: statsmodels GLM families reachable through the shared adapter, keyed by the
#: `glm_family` a model family declares.  Adding a row here adds a link in the
#: chain, not a branch in the logic.
_GLM_LINKS: dict[str, str] = {
    "gaussian": "Gaussian",
    "binomial": "Binomial",
    "poisson": "Poisson",
}
_SEPARATION_CHECKS = {"Binomial": refuse_separated_binary, "Poisson": refuse_separated_counts}


def survey_frame(frame, y, x, categorical, exposure, outcomes):
    """Read one common sample and freeze categorical contrasts before refitting."""
    from ..cleaning import as_outcome
    from ..data_v2 import all_nonnegative_integers
    from ..econometrics.fit_support import fitted_predictors
    from ..formula_terms import public_term, quote_column

    columns = [y, *x, *([exposure] if exposure else [])]
    frame = frame.dropna(subset=columns)
    if not len(frame):
        raise ValueError(f"No complete rows for {', '.join(columns)}. Check missing values before fitting.")
    frame = frame.assign(**{y: as_outcome(frame[y]), **fitted_predictors(frame, x)})
    if "binary" in outcomes and not frame[y].isin((0, 1)).all():
        raise ValueError(f"Outcome {y!r} must be binary. Use 0 and 1 or choose another model.")
    if "count" in outcomes and not all_nonnegative_integers(frame[y].to_numpy(dtype=float)):
        raise ValueError(f"Outcome {y!r} must contain nonnegative integer counts. Check its units or choose another model.")
    if exposure:
        duration = pd.to_numeric(frame[exposure], errors="coerce")
        if not (np.isfinite(duration) & duration.gt(0)).all():
            raise ValueError(f"Exposure {exposure!r} must contain positive finite durations. Check the exposure column.")
        frame = frame.assign(**{exposure: duration})
    categories = set(categorical or ()).intersection(x)
    for name in x:
        if pd.api.types.is_numeric_dtype(frame[name]) and not np.isfinite(frame[name]).all():
            raise ValueError(f"Predictor {name!r} has nonfinite entries. Correct those observations before fitting.")
    if categories or any(not pd.api.types.is_numeric_dtype(frame[col]) for col in x):
        from patsy import dmatrix
        from ..econometrics.runner import check_indicator_columns

        check_indicator_columns(frame, x, categories, require_contrasts=True)
        terms = [f"C({quote_column(col)})" if col in categories else quote_column(col) for col in x]
        matrix = dmatrix(" + ".join(terms), frame, return_type="dataframe", NA_action="raise")
        names = [public_term(name) for name in matrix.columns[1:]]
        extra = {}
        for name, term in zip(names, matrix.columns[1:], strict=True):
            if name not in x:
                if name in frame:
                    raise ValueError(f"Contrast {name!r} already names a column. Rename the column.")
                extra[name] = matrix[term]
        frame = frame.assign(**extra)
        x = names
    require_unique_terms(["Intercept", "(Intercept)", *x])
    return frame, x


def build_design_from_artifacts(frame: pd.DataFrame, artifacts: dict) -> SurveyDesign | None:
    """Assemble a design from the declarations block 1 wired into ctx.

    Returns None when nothing was declared, which is what keeps every existing
    run byte-identical: no declaration, no design, no change of path.
    """
    strata = str(artifacts.get("_survey_strata_col") or "").strip()
    psu = str(artifacts.get("_survey_psu_col") or "").strip()
    weight = str(artifacts.get("_sampling_weight") or "").strip()
    fpc_column = artifacts.get("_survey_fpc_col")
    if fpc_column is not None and not isinstance(fpc_column, str):
        raise SurveyEngineError("SURVEY_FPC_COLUMN_INVALID", "FPC requires one column name, without type coercion")
    fpc_column = (fpc_column or "").strip() or None
    from ..contracts.model.result_versions import fit_policy

    if not weight and (not (strata or psu) or fit_policy() < 2):
        return None
    if not (strata or psu):
        raise SurveyEngineError(
            "SURVEY_DESIGN_INCOMPLETE",
            "sampling_weight needs a declared design: give survey_strata_col "
            "and/or survey_psu_col. A clustered covariance is not a substitute -- "
            "it ignores the variance reduction stratification buys and yields no "
            "design degrees of freedom.",
            missing=[
                name for name, value in (
                    ("survey_strata_col", strata), ("survey_psu_col", psu)
                ) if not value
            ],
        )

    replicate_columns = list(artifacts.get("_survey_replicate_weights") or [])
    return SurveyDesign(
        frame=frame,
        weight=weight or None,
        strata=strata or None,
        psu=psu or None,
        fpc=fpc_column,
        lonely_psu=str(artifacts.get("_survey_lonely_psu") or "").strip() or "fail",
        subpop=str(artifacts.get("_survey_subpop") or "").strip() or None,
        replicate_type=str(artifacts.get("_survey_replicate_type") or "").strip() or None,
        replicate_weight_columns=replicate_columns,
    )


def fpc_summary(design: SurveyDesign) -> dict | None:
    """Persist the validated, full-design single-stage correction definition."""
    if design.fpc is None:
        return None
    fractions = design._fpc_fractions()
    fraction_units = bool((design.frame[design.fpc] <= 1).all())
    strata = []
    for stratum, count in design.psu_counts().items():
        fraction = fractions[str(stratum)]
        row = {"stratum": str(stratum), "sampled_psus": int(count),
               "sampling_fraction": fraction, "variance_factor": 1-fraction}
        if not fraction_units:
            row["population_psus"] = float(design.frame.loc[
                design._stratum_key == stratum, design.fpc].iloc[0])
        strata.append(row)
    return {"column": design.fpc, "units": "sampling_fraction" if fraction_units
            else "population_psu_count", "strata": strata}


def glm_estimator_spec(
    *, family: str, glm_family: str, y: str, x: Sequence[str],
    glm_link: str | None = None, exposure: str | None = None,
) -> EstimatorSpec:
    """One adapter for every family that declares a statsmodels GLM link.

    Both capabilities come for free here: GLMs are refittable under arbitrary
    weights and expose a score, so these families get the linearization channel
    as well as the replicate one.
    """
    import statsmodels.api as sm

    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
    from ..econometrics.fit_support import column_scales, linear_parameters, linear_covariance, linear_sample

    family_class = _GLM_LINKS.get(glm_family)
    if family_class is None:
        raise SurveyEngineError(
            "SURVEY_GLM_FAMILY_UNSUPPORTED",
            f"{family!r} declares glm_family={glm_family!r}, which the shared "
            "adapter does not link to statsmodels",
            declared=glm_family,
            available=sorted(_GLM_LINKS),
        )
    if glm_link is None:
        glm_link = getattr(MODEL_FAMILY_CONTRACTS.get(family), "survey_glm_link", None)
    links = {"identity": sm.families.links.Identity, "logit": sm.families.links.Logit,
             "probit": sm.families.links.Probit, "log": sm.families.links.Log}
    if glm_link not in links:
        raise SurveyEngineError("SURVEY_GLM_LINK_UNSUPPORTED", f"Declare a supported link for {family!r}.")
    sm_family = getattr(sm.families, family_class)(link=links[glm_link]())
    nonlinear = glm_link != "identity"
    terms = ["(Intercept)", *x]
    require_unique_terms(terms)

    def _design_matrix(frame: pd.DataFrame) -> np.ndarray:
        return np.column_stack(
            [np.ones(len(frame))] + [frame[name].to_numpy(dtype=float) for name in x]
        )

    def fit(frame: pd.DataFrame, weights: np.ndarray):
        exog = _design_matrix(frame)
        endog = frame[y].to_numpy(dtype=float)
        check = _SEPARATION_CHECKS.get(family_class)
        if check is not None:
            counted = weights > 0
            check(f"The survey-weighted model of {y!r}", endog[counted], exog[counted], terms)
        transform = None
        if nonlinear:
            offset = exog[0].copy()
            offset[0] = 0
            exog -= offset
            scales = column_scales(exog)
            exog /= scales
            transform = np.eye(len(scales))
            transform[0] -= offset
            transform /= scales
            duration = frame[exposure].to_numpy(dtype=float) if exposure else None
            model = sm.GLM(endog, exog, family=sm_family, freq_weights=weights / weights.mean(), exposure=duration)
            fitted = model.fit(tol=1e-13, tol_criterion="params", maxiter=200)
        else:
            fitted = sm.GLM(endog, exog, family=sm_family, freq_weights=weights).fit()
        if not fitted.converged and version_in_force() != LOSSY:
            raise ArithmeticError("The survey-weighted model did not converge.")
        return fitted, transform

    def estimates(fitted, transform):
        params = transform @ fitted.params if nonlinear else fitted.params
        if nonlinear and not np.isfinite(params).all():
            raise ArithmeticError(f"Nonfinite estimates for {y} on {', '.join(x)}. Check predictor scales and weights.")
        return dict(zip(terms, (float(v) for v in params), strict=True))

    def coordinates(frame):
        sample, origins = linear_sample(frame, list(x) if nonlinear else [y, *x])
        if not origins:
            return sample, None
        offsets = [0, *(origins.get(name, 0) for name in x)]

        def restore(point, covariance=None):
            values, transform = linear_parameters(list(point.values()), offsets, origins.get(y, 0))
            return (dict(zip(terms, values, strict=True)),
                    linear_covariance(transform, covariance, origins) if covariance is not None else transform)

        return sample, restore

    def refit(frame: pd.DataFrame, weights: np.ndarray) -> dict[str, float]:
        sample, restore = coordinates(frame)
        point = estimates(*fit(sample, np.asarray(weights, float)))
        return restore(point)[0] if restore else point

    def undefined(frame: pd.DataFrame) -> Callable[[np.ndarray], list[str]]:
        among = undefined_among(_design_matrix(frame))
        return lambda weights: [terms[at] for at in among(np.asarray(weights) > 0)]

    def fit_sample(frame, weights, need_influence):
        w = np.asarray(weights, dtype=float)
        fitted, transform = fit(frame, w)
        point = estimates(fitted, transform)
        if not need_influence:
            return point, None, fitted
        if nonlinear:
            score = fitted.model.score_obs(fitted.params, scale=1)
            information = -fitted.model.hessian(fitted.params, scale=1, observed=True)
            contributions = transform @ np.linalg.solve(information, score.T)
            return point, dict(zip(terms, contributions, strict=True)), fitted
        exog, endog = fitted.model.exog, fitted.model.endog
        mu = fitted.fittedvalues
        # d(eta)/d(mu) cancels for canonical links, leaving (y - mu) as the score.
        score = (endog - mu)
        bread = np.linalg.inv((exog.T * (w * fitted.family.weights(mu) if hasattr(fitted.family, "weights") else w)) @ exog)
        contrib = (exog * (w * score)[:, None]) @ bread.T
        return point, dict(zip(terms, contrib.T, strict=True)), fitted

    def influence(frame: pd.DataFrame, weights: np.ndarray) -> dict[str, np.ndarray]:
        sample, restore = coordinates(frame)
        point, scores, _ = fit_sample(sample, weights, True)
        if not restore:
            return scores
        return dict(zip(terms, restore(point)[1] @ np.asarray(list(scores.values())), strict=True))

    return EstimatorSpec(
        name=f"survey::{family}",
        refit=refit,
        influence=influence,
        fit_sample=fit_sample,
        coordinates=coordinates,
        undefined=undefined,
        consumes_design=False,
        metadata={"family": family, "glm_family": glm_family, "glm_link": glm_link, "terms": terms,
                  "outcomes": getattr(MODEL_FAMILY_CONTRACTS.get(family), "serves_outcome_types", ())},
    )
