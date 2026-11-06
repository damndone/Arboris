from __future__ import annotations

import ctypes
import math

import numpy as np

from . import native_time_series as common
from .engine.packs.time_series.errors import TimeSeriesPackError
from .native_time_series_abi import DOUBLE, SIZE

MAX_ETS_TREND_ROWS = 100_000
_MIN_GAIN, _MAX_GAIN = 0.0001, 0.9999
_MIN_PHI, _MAX_PHI = 0.8, 0.98


def validate_ets_trend_size(rows, holdout_periods):
    common._option_periods(holdout_periods, "holdout_periods", 0, common.MAX_HOLDOUT_PERIODS)
    if rows > MAX_ETS_TREND_ROWS:
        raise TimeSeriesPackError("TIME_SERIES_SIZE_LIMIT", f"ETS trend supports at most {MAX_ETS_TREND_ROWS} rows")
    if rows - holdout_periods < 4:
        raise TimeSeriesPackError("TIME_SERIES_TOO_FEW_OBSERVATIONS", "ETS trend requires at least four training outcomes")


def validate_ets_trend_parameters(alpha, beta, phi):
    alpha = common._option_number(alpha, "alpha")
    beta = common._option_number(beta, "beta")
    phi = common._option_number(phi, "phi")
    if not _MIN_GAIN <= beta <= alpha <= _MAX_GAIN:
        raise TimeSeriesPackError("TIME_SERIES_INVALID_OPTION", f"require {_MIN_GAIN} <= beta <= alpha <= {_MAX_GAIN}")
    if phi != 1.0 and not _MIN_PHI <= phi <= _MAX_PHI:
        raise TimeSeriesPackError("TIME_SERIES_INVALID_OPTION", f"phi must equal one or lie in [{_MIN_PHI}, {_MAX_PHI}]")
    return alpha, beta, phi


def _fit(symbol, values, future, critical, smoothing, model):
    estimates = np.empty(7, dtype=np.float64)
    forecast = np.empty((len(future), 2), dtype=np.float64)
    error = SIZE(-1)
    with common._native_checkpoint() as poll:
        status = symbol(
            values.ctypes.data_as(DOUBLE), values.size, *smoothing, len(future),
            estimates.ctypes.data_as(DOUBLE), estimates.size, forecast.ctypes.data_as(DOUBLE), forecast.size,
            ctypes.byref(error), poll,
        )
    if status:
        if status == 1 and error.value < values.size:
            raise TimeSeriesPackError("TIME_SERIES_NON_FINITE_VALUE", f"{model} requires a complete outcome at row {error.value}")
        code, message = {
            1: ("TIME_SERIES_BAD_INPUT", f"{model} rejected its input layout"),
            2: ("TIME_SERIES_NUMERIC_FAILURE", f"{model} exceeded its numerical range"),
            3: ("TIME_SERIES_TOO_FEW_OBSERVATIONS", f"{model} has too few training outcomes"),
            4: ("TIME_SERIES_ETS_TREND_UNIDENTIFIED", f"{model} has no identifiable positive innovation variance or initial state"),
            6: ("TIME_SERIES_SIZE_LIMIT", f"{model} specification exceeds the native limits"),
        }.get(status, ("TIME_SERIES_NATIVE_EXECUTION_ERROR", f"native {model} did not return a verified result"))
        raise TimeSeriesPackError(code, message)
    if not np.isfinite(estimates).all() or not np.isfinite(forecast).all():
        raise TimeSeriesPackError("TIME_SERIES_NUMERIC_FAILURE", f"native {model} returned a nonfinite result")
    initial_level, initial_slope, final_level, final_slope, variance, likelihood, n = map(float, estimates)
    fit = {
        "initial_level": initial_level, "initial_slope": initial_slope,
        "final_level": final_level, "final_slope": final_slope,
        "innovation_variance": variance, "log_likelihood": likelihood,
        "n_observed": int(n), "n_effective": int(n), "n_missing": 0,
        "aic": 2.0 * (3.0 - likelihood), "bic": 3.0 * math.log(n) - 2.0 * likelihood,
    }
    return fit, common._interval_forecast(forecast, future, critical, model)


def run_ets_trend(
    frame, *, time_col, outcome, alpha, beta, phi=1.0,
    forecast_periods=1, holdout_periods=0, confidence_level=0.95,
):
    smoothing = validate_ets_trend_parameters(alpha, beta, phi)
    trend = "A" if smoothing[2] == 1.0 else "Ad"
    model = f"ETS(A,{trend},N)"
    time, observations = common._series_columns(
        frame, time_col, outcome, lambda rows: validate_ets_trend_size(rows, holdout_periods),
    )
    common._option_periods(forecast_periods, "forecast_periods", 1, common.MAX_FORECAST_PERIODS)
    level, critical = common._prediction_level(confidence_level)
    data = common._prepare_series(time, observations, forecast_periods, holdout_periods)
    if data.n_observed != len(data.values):
        row = np.flatnonzero(~data.observed)[0]
        raise TimeSeriesPackError("TIME_SERIES_NON_FINITE_VALUE", f"{model} requires a complete outcome at row {row}")
    library, engine = common._loaded()
    symbol = library.arboris_ets_trend_fit
    holdout = None
    if holdout_periods:
        start = data.train_size
        labels = [common._time_label(t) for t in data.time[start:]]
        training_fit, prediction = _fit(symbol, data.values[:start], labels, critical, smoothing, model)
        count, metrics = common._holdout_metrics(data.values, data.observed, start, prediction)
        holdout = {
            "status": "completed", "training_steps": start, "training_observed": training_fit["n_observed"],
            "origin_time": common._time_label(data.time[start - 1]), "n_observed": count, "n_missing": 0,
            "training_fit": training_fit, "forecast": prediction, "metrics": metrics,
        }
    fit, forecast = _fit(symbol, data.values, data.future, critical, smoothing, model)
    return {
        "schema_version": 1, "model": f"ets_a_{trend.lower()}_n", "model_name": model, "engine": engine,
        "parameters": dict(zip(("alpha", "beta", "phi"), smoothing, strict=True)), "fit": fit,
        "policy": {
            "time_col": time_col, "outcome": outcome, "cadence": data.cadence, "components": ["A", trend, "N"],
            "smoothing_parameters": "fixed_innovations_coefficients", "initialization": "conditional_ml_initial_level_and_slope",
            "estimation": "conditional_gaussian_innovations_ml", "variance_estimation": "innovation_sse_over_n",
            "confidence_level": level, "missing": "reject", "forecast_interval": "gaussian_conditional_on_fitted_parameters",
            "holdout_method": "training_prefix_fit_fixed_origin",
        },
        "forecast": forecast, "holdout": holdout,
    }
