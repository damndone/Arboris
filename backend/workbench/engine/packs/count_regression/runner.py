"""Numerical implementations owned by this model family pack."""
from __future__ import annotations
from typing import Any
import pandas as pd
import statsmodels.formula.api as smf
from ....checks.fit_checks import refuse_separated_counts, refuse_separated_model
from ....contracts.model.result_versions import fit_policy
from ....econometrics.normalize import normalize_statsmodels_result
from ....econometrics.fit_support import (
    ordinary_formula, _ensure_numeric_y, _ensure_numeric_x,
    _add_engine, _root_cause_suffix, _attach_average_marginal_effects, fit_at_optimum,
)

def run_poisson(
    frame: pd.DataFrame, y: str, x: list[str], model_id: str,
    exposure_col: str | None = None,
    categorical_x: set[str] | None = None,
) -> tuple[dict[str, Any], Any]:
    frame = _ensure_numeric_y(frame, y)
    series = frame[y].dropna()
    if (series < 0).any():
        raise ValueError(
            f"Poisson model requires non-negative y, "
            f"but column '{y}' has negative values."
        )
    if not pd.api.types.is_numeric_dtype(series):
        raise ValueError(
            f"Poisson model requires numeric y, "
            f"but column '{y}' is non-numeric."
        )
    if not (series == series.astype(int)).all():
        raise ValueError(
            f"Poisson model requires integer y (counts), "
            f"but column '{y}' has non-integer values."
        )

    cat = categorical_x or set()
    if fit_policy() >= 4:
        text = [name for name in x if name not in cat and name in frame and not pd.api.types.is_numeric_dtype(frame[name])]
        if text:
            frame = _ensure_numeric_x(frame.copy(deep=False), text)
    formula = ordinary_formula(frame, y, x, cat)

    if exposure_col is not None and fit_policy() >= 5:
        import numpy as np

        if exposure_col not in frame:
            raise ValueError(f"Exposure {exposure_col!r} is missing. Select a column with positive durations.")
        duration = pd.to_numeric(frame[exposure_col], errors="coerce")
        if not (np.isfinite(duration) & duration.gt(0)).fillna(False).all():
            raise ValueError(f"Exposure {exposure_col!r} must contain positive finite durations. "
                             "Check missing or nonpositive values before fitting.")
        frame = frame.assign(**{exposure_col: duration})

    exposure_actually_used = False

    def solve(model: Any) -> Any:
        fitted = model.fit(disp=False, maxiter=100)
        if fit_policy() >= 5 and getattr(fitted, "method", None) == "IRLS" and fitted.converged:
            from ....econometrics.count_models import with_final_information

            return with_final_information(fitted, observed=False)
        return fitted

    def solved(model: Any) -> Any:
        refuse_separated_model("The Poisson model", model, refuse_separated_counts)
        return fit_at_optimum(model, solve)

    if exposure_col is not None and exposure_col in frame.columns:
        exposure_vals = frame[exposure_col].values
        if (exposure_vals <= 0).any():
            import warnings
            warnings.warn(
                f"Exposure column '{exposure_col}' contains non-positive values "
                f"(zeros or negatives). Falling back to standard Poisson "
                f"without exposure adjustment."
            )
            fitted = solved(smf.poisson(formula=formula, data=frame))
        else:
            from statsmodels.genmod.families import Poisson
            fitted = solved(smf.glm(
                formula=formula, data=frame,
                family=Poisson(),
                exposure=exposure_vals,
            ))
            exposure_actually_used = True
    else:
        fitted = solved(smf.poisson(formula=formula, data=frame))

    if not getattr(fitted, "converged", True):
        raise ValueError(
            f"Poisson model {model_id} did not converge."
        )
    result = normalize_statsmodels_result(fitted, model_id)
    if exposure_actually_used:
        result["model_type"] = "poisson_rate"
        result["exposure_col"] = exposure_col
    else:
        result["model_type"] = "poisson"
    _attach_average_marginal_effects(result, fitted)
    return _add_engine(result), fitted



def run_negative_binomial(
    frame: pd.DataFrame,
    y: str,
    x: list[str],
    model_id: str,
    categorical_x: set[str] | None = None,
    *,
    dispersion: str = "mean",
    alpha: float | None = None,
) -> tuple[dict[str, Any], Any]:
    from ....econometrics.count_models import fit_negative_binomial

    frame = _ensure_numeric_y(frame, y)
    frame = _ensure_numeric_x(frame, x)
    cat = categorical_x or set()
    formula = ordinary_formula(frame, y, x, cat)
    try:
        return fit_negative_binomial(frame, formula, model_id, dispersion=dispersion, alpha=alpha, y_column=y)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(
            f"Negative Binomial model {model_id} failed to fit.{_root_cause_suffix(exc)}"
        ) from exc



def run_glm(
    frame: pd.DataFrame,
    y: str,
    x: list[str],
    model_id: str,
    family_name: str,
    categorical_x: set[str] | None = None,
    *,
    alpha: float | None = None,
) -> tuple[dict[str, Any], Any]:
    from ....econometrics.count_models import fit_glm

    frame = _ensure_numeric_y(frame, y)
    frame = _ensure_numeric_x(frame, x)
    cat = categorical_x or set()
    formula = ordinary_formula(frame, y, x, cat)
    try:
        return fit_glm(frame, formula, model_id, family_name, alpha=alpha)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(
            f"GLM model {model_id} failed to fit.{_root_cause_suffix(exc)}"
        ) from exc
