"""Shared formula preparation and result normalization for model-owned fits."""
from __future__ import annotations
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
import numpy as np
import pandas as pd
from ..cleaning import as_outcome, read_column
from ..column_types import LOSSY, version_in_force
from ..contracts.model.result_versions import fit_policy
from ..contracts.model.term_names import require_unique_terms
from ..formula_terms import quote_column
from ..data_v2 import exact_contrast_unit

_ORTHOGONAL = 1e-10
_AT_OPTIMUM = 1e-12
_DISPARATE = 2.0 ** 20
_NOTABLE = 2.0 ** 10

_rescaled_terms: ContextVar[set[str] | None] = ContextVar("rescaled_terms", default=None)


@contextmanager
def noting_rescaled_terms() -> Iterator[set[str]]:
    """Collect the terms whose fit was redone on rescaled columns, for the stage to disclose."""
    terms: set[str] = set()
    token = _rescaled_terms.set(terms)
    try:
        yield terms
    finally:
        _rescaled_terms.reset(token)


def note_rescaled(names: Sequence[str], scales: np.ndarray) -> None:
    terms = _rescaled_terms.get()
    if terms is not None:
        extreme = np.maximum(scales, 1 / scales)
        terms.update(str(name) for name, size in zip(names, extreme) if size >= min(_NOTABLE, extreme.max()))


def column_scales(design: Any) -> np.ndarray:
    """Each column's size as a power of two, so dividing by it and multiplying back loses nothing."""
    largest = np.abs(np.asarray(design, dtype=float)).max(axis=0, initial=0.0)
    usable = np.isfinite(largest) & (largest > 0)
    return np.where(usable, 2.0 ** np.round(np.log2(np.where(usable, largest, 1.0))), 1.0)


def far_from_one(scales: np.ndarray) -> bool:
    """Whether a column is so large or small that its unit, not the data, can stop a solver early."""
    return bool(np.maximum(scales, 1 / scales).max() > 256)


def disparate_scales(design: Any) -> np.ndarray | None:
    """The column scales when the sizes are too far apart to share one cross-product or tolerance."""
    if version_in_force() == LOSSY:
        return None
    scales = column_scales(design)
    return scales if scales.max() / scales.min() > _DISPARATE else None


def with_small_columns_rescaled(frame: pd.DataFrame, names: Sequence[str]) -> pd.DataFrame:
    """Covariates below 1/256 brought near one, for estimators that report no coefficient on them.

    Their propensity fit stops on an absolute gradient, which a small column meets before its optimum.
    """
    names = [name for name in names if name in frame.columns and pd.api.types.is_float_dtype(frame[name])]
    if version_in_force() == LOSSY or not names:
        return frame
    scales = column_scales(frame[names].dropna())
    small = {name: scale for name, scale in zip(names, scales) if scale < 1 / 256}
    if not small:
        return frame
    note_rescaled(list(small), np.array(list(small.values())))
    return frame.assign(**{name: frame[name] / scale for name, scale in small.items()})


def rescaled_design(model: Any) -> np.ndarray:
    """The columns a least-squares fit was solved on: its own, or the rescaled ones."""
    scales = getattr(model, "column_scales", None)
    return np.asarray(model.wexog, dtype=float) if scales is None else model.wexog / scales


class ContrastError(ValueError):
    """The selected units cannot preserve the requested differences."""


def _contrast_error(name):
    return ContrastError(f"NUMERIC_CONTRAST_UNSAFE: {name} has differences outside reliable precision. "
                         "Subtract an exact common origin or use a larger measurement unit before fitting.")


def _ordered_integers(series, fill):
    if series.dtype.kind == "i":
        return series.to_numpy(dtype=np.int64, na_value=fill).view(np.uint64) ^ np.uint64(1 << 63)
    return series.to_numpy(dtype=np.uint64, na_value=fill)


def _offset_values(series, origin):
    if series.dtype.kind not in "iu":
        result = series.astype(float) - float(origin)
        return result - (origin - int(float(origin))) if isinstance(origin, int) else result
    if not len(series) or series.isna().all():
        return series.astype(float)
    low, high = int(series.min()), int(series.max())
    whole = int(origin)
    if max(abs(low - whole), abs(high - whole)) > 2**53:
        if fit_policy() >= 7 and origin == low and exact_contrast_unit(series, low, high):
            return series.astype(float) - float(low)
        raise _contrast_error(series.name)
    values = _ordered_integers(series, low)
    delta = (values - values.min()).astype(np.int64) + (low - whole)
    result = pd.Series(delta.astype(float), index=series.index, name=series.name)
    if origin != whole:
        result -= origin - whole
    return result.mask(series.isna())


def offset_consumes_precision(origin, span):
    return span > 0 and abs(origin) * np.finfo(float).eps > _AT_OPTIMUM * span


def linear_origins(data, names, *, condition=False, exact_limit=2**53):
    """Offsets for additive columns in a design that includes a constant."""
    if fit_policy() < 6:
        return {}
    origins = {}
    for name in dict.fromkeys(names):
        values = data[name]
        if values.dtype.kind not in "iuf":
            continue
        low, high = values.min(), values.max()
        if pd.isna(low):
            continue
        if values.dtype.kind in "iu":
            low, high = int(low), int(high)
            origin = (low + high) // 2
            wide = max(abs(low), abs(high)) > exact_limit
            if fit_policy() >= 7 and high - low > 2**54 and exact_contrast_unit(values, low, high):
                if condition and abs(origin) > high - low:
                    origins[name] = low
                continue
        else:
            low, high = float(low), float(high)
            origin = low / 2 + high / 2
            wide = False
        if wide or offset_consumes_precision(origin, high - low) or (condition and abs(origin) > high - low):
            origins[name] = origin
    return origins


def relative_groups(groups):
    """Measure group contrasts in a common coordinate before conversion to doubles."""
    arrays = {name: np.asarray(values) for name, values in groups.items()}
    if not arrays or any(v.ndim != 1 or not v.size or v.dtype.kind not in "iuf" for v in arrays.values()):
        return groups
    low = min(v.min().item() for v in arrays.values())
    high = max(v.max().item() for v in arrays.values())
    origin = (low+high)//2 if isinstance(low, int) and isinstance(high, int) else low/2+high/2
    if not (offset_consumes_precision(origin, high-low) or max(abs(low), abs(high)) > 2**53):
        return arrays
    return {name: _offset_values(pd.Series(v, name=name, copy=False), origin).to_numpy()
            for name, v in arrays.items()}


def relative_frame(data, origins):
    if not origins:
        return data
    result = data.copy(deep=False)
    for name, origin in origins.items():
        if name in data:
            result[name] = _offset_values(data[name], origin)
    return result


def linear_sample(data, names, required=()):
    if fit_policy() < 6:
        return data, {}
    subset = list(dict.fromkeys([*names, *required]))
    missing = any(data[name].hasnans for name in subset)
    if not missing:
        origins = linear_origins(data, names)
        return relative_frame(data, origins), origins
    keep = data[subset].notna().all(axis=1)
    sample = data.loc[keep, list(dict.fromkeys(names))]
    origins = linear_origins(sample, names)
    if not origins:
        return data, {}
    result = data.copy(deep=False)
    for name, origin in origins.items():
        values = np.full(len(data), np.nan)
        values[keep.to_numpy()] = _offset_values(sample[name], origin)
        result[name] = values
    return result, origins


def within_values(values, entities, *, allow_scale=False):
    """Preserve differences before a within-unit estimator converts values to doubles."""
    if fit_policy() < 6 or values.dtype.kind not in "iuf":
        return values, 1
    if values.dtype.kind == "f":
        low, high = values.min(), values.max()
        if pd.notna(low) and np.isfinite([low, high]).all() and offset_consumes_precision(low, high - low):
            return values - low, 1
        return values, 1
    if not len(values) or pd.isna(low := values.min()):
        return values, 1
    high = int(values.max())
    if max(abs(int(low)), abs(high)) <= 2**52 and not offset_consumes_precision(int(low), high - int(low)):
        return (values if values.dtype == np.dtype("int64") else values.astype(float)), 1
    codes = _ordered_integers(values, np.iinfo(np.int64 if values.dtype.kind == "i" else np.uint64).max)
    minimum = pd.Series(codes, index=values.index).groupby(entities, sort=False).transform("min")
    distance = codes - minimum.to_numpy(dtype=np.uint64)
    distance[values.isna().to_numpy()] = 0
    unit = 1
    if int(distance.max()) > 2**53:
        unit = int(np.gcd.reduce(distance)) if allow_scale else 1
        if int(distance.max()) // unit > 2**53:
            raise _contrast_error(values.name)
        distance = distance // np.uint64(unit)
    changed = pd.Series(distance.astype(float), index=values.index, name=values.name)
    return changed.mask(values.isna()), unit


def restore_mean(values, origin):
    if not origin:
        return values
    high = float(origin)
    tail = origin - int(high) if isinstance(origin, int) else 0.0
    return (values + tail) + high


def linear_parameters(params, offsets, outcome, index=0):
    from fractions import Fraction

    estimates = np.asarray(params, dtype=float).copy()
    shift = Fraction(float(estimates[index])) + Fraction(outcome)
    for offset, coefficient in zip(offsets, estimates, strict=True):
        if offset:
            shift -= Fraction(offset) * Fraction(float(coefficient))
    estimates[index] = float(shift)
    transform = np.eye(len(offsets))
    transform[index] -= offsets
    return estimates, transform


def linear_covariance(transform, matrix, origins):
    covariance = transform @ np.asarray(matrix) @ transform.T
    if not np.isfinite(covariance).all() or np.any(np.diag(covariance) < 0):
        raise _contrast_error(", ".join(origins))
    return covariance


class TranslatedLinearFit:
    """Keep diagnostics on the well-conditioned fit and report parameters in the requested coordinates."""

    def __init__(self, fit, origins, outcome):
        from copy import copy

        self._fit = fit
        self._origins = origins
        self._response_name = outcome
        self._outcome = origins.get(outcome, 0)
        core = getattr(fit, "_results", fit)
        terms = {_formula_term(name): value for name, value in origins.items() if name != outcome}
        offset = [terms.get(term, 0) for term in core.model.exog_names]
        index = core.model.data.const_idx
        if index is None or not np.all(core.model.exog[:, index] == 1):
            raise _contrast_error(", ".join(origins))
        if fit_policy() >= 7:
            self.contrast_basis = index, offset, self._outcome, core.params, core.cov_params()
        self._offset = np.asarray(offset, dtype=float)
        public = copy(core)
        public.params, transform = linear_parameters(core.params, offset, self._outcome, index)
        public.normalized_cov_params = linear_covariance(transform, core.normalized_cov_params, origins)
        public.cov_params_default = linear_covariance(transform, core.cov_params(), origins)
        public._cache = {"scale": core.scale}
        self._inference = public if core is fit else type(fit)(public)
        self.fittedvalues = restore_mean(fit.fittedvalues, self._outcome)

    def __getattr__(self, key):
        if key in {"params", "bse", "cov_params", "normalized_cov_params", "cov_params_default",
                   "conf_int", "pvalues", "tvalues", "t_test", "f_test", "wald_test"}:
            return getattr(self._inference, key)
        return getattr(self._fit, key)

    def get_robustcov_results(self, *args, **kwargs):
        fitted = self._fit.get_robustcov_results(*args, **kwargs)
        return TranslatedLinearFit(fitted, self._origins, self._response_name)

    def predict(self, exog=None, transform=True, *args, **kwargs):
        if exog is None:
            return self.fittedvalues
        shifts = {key: value for key, value in self._origins.items() if key != self._response_name}
        values = relative_frame(exog, shifts) if transform else np.asarray(exog) - self._offset
        return restore_mean(self._fit.predict(values, transform, *args, **kwargs), self._outcome)


def restore_linear(fitted, origins, y):
    if not origins:
        return fitted
    if (_residual_leans_on_a_column(fitted) or not np.isfinite(fitted.wresid).all()
            or fitted.ssr > fitted.centered_tss * (1 + _ORTHOGONAL)):
        raise _contrast_error(", ".join(origins))
    return TranslatedLinearFit(fitted, origins, y)


def interval_collapsed(row):
    return row.get("std_error") and row.get("ci_lower") is not None and row["ci_lower"] == row.get("ci_upper")


def record_linear_origins(result, origins):
    if not origins:
        return
    result["fit_policy_version"] = fit_policy()
    result["linear_origins"] = {name: str(value) for name, value in origins.items()}
    message = "Large offsets removed before fitting and restored in the results: " + ", ".join(origins) + "."
    for row in result["coefficients"].values():
        if interval_collapsed(row):
            row["ci_lower"] = row["ci_upper"] = None
            message += " An interval is too narrow to represent in the original units. Rebase the outcome to display it."
    result["method_notice"] = message


def _residual_leans_on_a_column(fitted: Any) -> bool:
    design = fitted.model.wexog
    lengths = np.linalg.norm(design, axis=0) * np.linalg.norm(fitted.model.wendog)
    lean = np.abs(design.T @ fitted.wresid)
    return not np.all(lean[lengths > 0] <= _ORTHOGONAL * lengths[lengths > 0])


def least_squares(model: Any) -> Any:
    """statsmodels' least squares, solved again on rescaled columns when a column's size cost it accuracy.

    The residual of a least-squares fit is orthogonal to every column, whatever the units. A fit
    that meets this is returned as statsmodels computed it.
    """
    fitted = model.fit()
    if version_in_force() == LOSSY:
        return fitted
    deficient = model.rank < model.wexog.shape[1]
    if not deficient and not _residual_leans_on_a_column(fitted):
        return fitted
    scales = column_scales(model.wexog)
    scaled = model.wexog / scales
    rank = (int(np.linalg.matrix_rank(scaled)) if fit_policy() >= 5 else
            int(np.linalg.matrix_rank(np.diag(np.linalg.svd(scaled, compute_uv=False)))))
    if rank <= model.rank and not _residual_leans_on_a_column(fitted):
        return fitted
    inverse = np.linalg.pinv(scaled, rcond=1e-15)
    model.pinv_wexog = inverse / scales[:, None]
    model.normalized_cov_params = inverse @ inverse.T / np.outer(scales, scales)
    model.rank = rank
    model.df_model = float(rank - model.k_constant)
    model.df_resid = float(model.nobs - rank)
    model.column_scales = scales
    note_rescaled(model.exog_names, scales)
    return model.fit()


def in_original_units(fitted: Any, model: Any, scales: np.ndarray) -> Any:
    """Restate a fit on columns divided by ``scales`` as a fit of ``model``, whose columns are not."""
    results = getattr(fitted, "_results", fitted)
    estimates = np.asarray(results.params)
    results.params = (estimates.T / scales).T
    scales = np.resize(scales, estimates.size)
    units = np.outer(scales, scales)
    results.normalized_cov_params = np.asarray(results.normalized_cov_params) / units
    if getattr(results, "cov_params_default", None) is not None:
        results.cov_params_default = np.asarray(results.cov_params_default) / units
    for name in ("df_model", "df_resid", "rank"):
        if hasattr(results.model, name):
            setattr(model, name, getattr(results.model, name))
    results.model = model
    getattr(results, "_cache", {}).clear()
    note_rescaled(model.exog_names, scales[: len(model.exog_names)])
    return fitted


def short_of_the_optimum(fitted: Any, *, within: float = _AT_OPTIMUM) -> bool:
    """Whether one more Newton step would move the estimates by over a millionth of a standard error.

    ``within`` is the square of that distance. It does not depend on any column's units.
    """
    covariance = getattr(fitted, "_results", fitted).normalized_cov_params
    if not getattr(fitted, "converged", True) or covariance is None:
        return True
    score = np.asarray(fitted.model.score(np.asarray(fitted.params)))
    return not float(score @ np.asarray(covariance) @ score) <= within


def _same_model(model: Any, design: np.ndarray) -> Any:
    return type(model)(model.endog, design, **model._get_init_kwds())


def checked_likelihood(model, fit, names, on_design=_same_model):
    """Verify the actual final solve in comparable coordinates, before restoring public units."""
    import warnings
    from statsmodels.tools.sm_exceptions import ConvergenceWarning

    if fit_policy() < 7:
        return fit_at_optimum(model, fit, on_design)
    scales = column_scales(model.exog)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", ConvergenceWarning)
            rescale = far_from_one(scales)
            stable = on_design(model, model.exog / scales) if rescale else model
            fitted = fit(stable)
        params = np.asarray(fitted.params)
        flags = getattr(fitted, "mle_retvals", {})
        if (not flags.get("converged", True) or flags.get("warnflag", 0) or not np.isfinite(params).all()
                or short_of_the_optimum(fitted)):
            raise ValueError("solver or score check failed")
        likelihood = float(fitted.llf)
        null = float(stable.loglike(np.zeros_like(params)))
        if not np.isfinite([likelihood, null]).all() or likelihood < null - 64 * np.spacing(abs(null)):
            raise ValueError("likelihood check failed")
        covariance = np.asarray(fitted.cov_params())
        if not np.isfinite(covariance).all():
            raise ValueError("invalid covariance")
        np.linalg.cholesky(covariance)
        if rescale:
            with np.errstate(over="raise", divide="raise", invalid="raise"):
                fitted = in_original_units(fitted, model, scales)
        if not np.all(np.isfinite(fitted.bse) & (np.asarray(fitted.bse) > 0)):
            raise ValueError("unrepresentable standard errors")
        return fitted
    except (ValueError, ArithmeticError, np.linalg.LinAlgError, ConvergenceWarning) as exc:
        raise ValueError(f"No verified finite optimum for {', '.join(names)} ({exc}). "
                         "Check overlap and independent variation or rescale these variables.") from exc


def fit_at_optimum(
    model: Any, fit: Callable[[Any], Any], on_design: Callable[[Any, np.ndarray], Any] = _same_model,
) -> Any:
    """``fit(model)``, or the fit on rescaled columns when a column's size kept it from the optimum.

    A fit that fails on columns of ordinary size keeps its own error: their units did not cause it.
    """
    if version_in_force() == LOSSY:
        return fit(model)
    try:
        fitted = fit(model)
        scales = column_scales(model.exog)
        if not short_of_the_optimum(fitted) or (scales == 1).all():
            return fitted
    except (ValueError, np.linalg.LinAlgError):
        scales = column_scales(model.exog)
        if not far_from_one(scales):
            raise
    return in_original_units(fit(on_design(model, model.exog / scales)), model, scales)


def numeric_predictors(frame: pd.DataFrame, columns: Sequence[str]) -> pd.DataFrame:
    """The predictors as numbers, for a fit that has no categories; text is refused by name and value."""
    for name in columns:
        if pd.api.types.is_numeric_dtype(frame[name]):
            continue
        present = frame[name].dropna().astype(str)
        unread = present[pd.to_numeric(present, errors="coerce").isna()]
        if len(unread):
            raise ValueError(
                f"PREDICTOR_IS_TEXT: {name!r} holds text such as {unread.iloc[0][:40]!r}, and this model reads only numbers. "
                "Recode it to numeric columns with a Data operation, then use those.")
    return frame[list(columns)].apply(pd.to_numeric, errors="raise")


def refuse_out_of_range(frame: pd.DataFrame, columns: Sequence[str]) -> None:
    """Name the predictor whose size, not redundancy, made a solver report a rank-deficient design."""
    if version_in_force() == LOSSY or not all(pd.api.types.is_numeric_dtype(frame[name]) for name in columns):
        return
    design = frame[list(columns)].dropna().to_numpy(dtype=float)
    scales = column_scales(design)
    extreme = np.maximum(scales, 1 / scales)
    if extreme.max() <= _DISPARATE or np.linalg.matrix_rank(
            np.column_stack([np.ones(len(design)), design / scales])) <= design.shape[1]:
        return
    name = columns[int(extreme.argmax())]
    raise ValueError(
        f"PREDICTOR_OUT_OF_RANGE: {name!r} holds values around {scales[extreme.argmax()]:.0e}, too far from the size of "
        "the other columns to estimate together. Change its unit with a Data operation, for example to millions, and run again."
    )


def _formula_term(column: str, categorical: bool = False) -> str:
    quoted = quote_column(column)
    if categorical:
        return f"C({quoted})"
    return quoted



def ordinary_formula(frame: pd.DataFrame, y: str, x: list[str], categories: set[str]) -> str:
    """Check the joint sample before Patsy constructs levels or statsmodels reduces empty arrays."""
    if fit_policy() >= 5:
        from .runner import check_indicator_columns

        if not x:
            raise ValueError(f"Select at least one predictor for {y} before fitting.")
        require_unique_terms(x)
        names = [y, *x]
        missing = [name for name in names if name not in frame]
        if missing:
            raise ValueError(f"Missing columns: {', '.join(missing)}. Select columns present in the data.")
        complete = np.ones(len(frame), dtype=bool)
        for name in names:
            complete &= frame[name].notna().to_numpy()
        if not complete.any():
            incomplete = [name for name in names if frame[name].isna().any()]
            raise ValueError(f"0 complete rows out of {len(frame):,} for {', '.join(names)}. "
                             f"Check missing values in {', '.join(incomplete or names)} and any row filters.")
        factors = [name for name in x if name in categories or not pd.api.types.is_numeric_dtype(frame[name])]
        if factors:
            check_indicator_columns(frame.loc[complete, factors], factors, categories, require_contrasts=True)
    return _ols_formula(y, [_formula_term(column, column in categories) for column in x])


def _ols_formula(y: str, terms: list[str]) -> str:
    return f"{_formula_term(y)} ~ {' + '.join(terms)}"



def _ensure_numeric_y(frame: pd.DataFrame, y: str) -> pd.DataFrame:
    series = frame[y]
    if pd.api.types.is_numeric_dtype(series):
        return frame
    if version_in_force() != LOSSY:
        frame[y] = as_outcome(series)
        return frame
    converted = pd.to_numeric(series, errors="coerce")
    if converted.isna().all():
        cleaned = series.astype(str).str.replace(r"[$,€£¥\s%]", "", regex=True)
        converted = pd.to_numeric(cleaned, errors="coerce")
    if converted.isna().all():
        raise ValueError(
            f"Column '{y}' is non-numeric and could not be converted. "
            f"Check that the correct sheet, column, and transpose setting are selected."
        )
    frame[y] = converted
    return frame



def _ensure_numeric_x(frame: pd.DataFrame, x: list[str]) -> pd.DataFrame:
    for col in x:
        if col not in frame.columns:
            continue
        series = frame[col]
        if pd.api.types.is_numeric_dtype(series):
            continue
        if version_in_force() != LOSSY:
            reading = read_column(series)
            if reading.kind == "number":
                frame[col] = reading.values
            continue
        converted = pd.to_numeric(series, errors="coerce")
        if converted.notna().sum() > 0:
            frame[col] = converted
    return frame



def fitted_predictors(frame: pd.DataFrame, x: list[str]) -> pd.DataFrame:
    """The predictor columns with the values a fit reads, under the column type rule in force."""
    return _ensure_numeric_x(frame.loc[:, x], x)


def _add_engine(result: dict[str, Any], *, engine: str = "statsmodels") -> dict[str, Any]:
    result["engine"] = engine
    return result



def _root_cause_suffix(exc: Exception) -> str:
    message = " ".join(str(exc).split())
    if not message:
        message = type(exc).__name__
    return f" Root cause: {message[:200]}"



def _attach_average_marginal_effects(result: dict[str, Any], fitted: Any) -> dict[str, Any]:
    """Add average marginal effects to a GLM-family result.

    logit, probit and poisson report coefficients on the log-odds or log-rate
    scale, which nobody interprets directly -- so without this the last step of
    the analysis was left for the user to do by hand, while ordinal and
    multinomial runs already carried it.

    The record shape is deliberately identical to the one those two families
    emit, so a consumer reads marginal effects the same way everywhere rather
    than learning a second layout.  Failure is non-fatal: a model that cannot
    produce them still returns its estimates, with the reason recorded.
    """
    from .normalize import _public_term

    try:
        frame = fitted.get_margeff(at="overall").summary_frame()
        records = frame.reset_index().to_dict(orient="records")
        for record in records:
            # statsmodels labels rows with the formula term, `Q('x1')`, while
            # coefficients are keyed by the plain column. Leaving both shapes in
            # one payload would make marginal effects impossible to line up with
            # the estimates they belong to.
            raw = record.pop("index", None)
            term = _public_term(raw) if raw is not None else None
            record["term"] = term
            record["index"] = term
        if fit_policy() >= 5:
            invalid = [str(row["term"]) for row in records if any(
                isinstance(value, float) and not np.isfinite(value) for value in row.values()
            )]
            if invalid:
                variables = ", ".join(invalid[:5])
                reason = (f"Average marginal effects unavailable due to non-finite statistics for {variables}. "
                          "Check independent variation and use supported prediction contrasts.")
                result["marginal_effects"] = []
                result["marginal_effects_unavailable_reason"] = reason
                result["method_notice"] = " ".join(filter(None, (result.get("method_notice"), reason)))
                return result
        result["marginal_effects"] = records
        result["marginal_effects_basis"] = "average_marginal_effect"
    except Exception as exc:  # noqa: BLE001 - reported, not swallowed
        result["marginal_effects"] = []
        result["marginal_effects_unavailable_reason"] = type(exc).__name__
    return result
