"""Time-series pack adapters (ACF/PACF, unit roots, ARIMA, VAR/IRF, cointegration, VECM, Granger)."""

from __future__ import annotations

from functools import cache
from types import MappingProxyType

import pandas as pd

from .base import Request, Result, _binding, _binding_columns, _frame, _option, _request_parts, execute_frame_pack, frame_call


def validate_time_series_inputs(frame: pd.DataFrame | None, request: Request) -> None:
    from workbench.engine.packs.time_series.input import validate_time_series_inputs as validate

    _, bindings, options = _request_parts(request)
    time_column = _binding(bindings, "time")
    time_order = str(_option(options, "time_order"))
    values = [column for role in bindings if role != "time" for column in _binding_columns(bindings, role)]
    validate(_frame(frame), time_column=time_column, value_columns=values, time_order=time_order)


def execute_time_series(frame: pd.DataFrame | None, request: Request) -> Result:
    return execute_frame_pack(frame, request, "time-series", _time_series_calls())


@cache
def _time_series_calls():
    from workbench.engine.packs import time_series as pack

    time = {"time": "time_column"}
    single = {**time, "value": "value_column"}
    multiple = {**time, "values": "value_columns"}
    forecast = {"forecast_horizon": 1, "confidence_level": 0.95}
    stability = {"trend": "c", "stability_policy": "reject_unstable"}
    differences = {"det_order": 0, "k_ar_diff": 1}
    return MappingProxyType({
        "time_series.acf": frame_call(pack.run_acf, single, confidence_level=0.95, adjusted=False),
        "time_series.pacf": frame_call(pack.run_pacf, single, confidence_level=0.95, method="ywm"),
        "time_series.adf": frame_call(pack.run_adf, single, regression="c", autolag="aic", max_lag=12),
        "time_series.kpss": frame_call(pack.run_kpss, single, regression="c", nlags="auto"),
        "time_series.arima": frame_call(pack.fit_arima, single, seasonal_order=(0, 0, 0, 0), trend="c", **forecast),
        "time_series.var": frame_call(pack.fit_var, multiple, **forecast, **stability),
        "time_series.irf": frame_call(
            pack.run_irf, multiple, horizon=10, orthogonalized=True, confidence_level=0.95,
            ci_method="asymptotic_normal", **stability,
        ),
        "time_series.cointegration": frame_call(
            pack.run_cointegration, multiple, confidence_level=0.95, max_lag=1, trend="c", **differences,
        ),
        "time_series.vecm": frame_call(pack.fit_vecm, multiple, **differences, **forecast),
        "time_series.granger": frame_call(pack.run_granger, time, test="ssr_ftest"),
    })
