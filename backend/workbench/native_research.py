"""Declarations for the built-in native research operations."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from typing import Any, Mapping

from .checks.ar_cancellation import check_cancellation


@dataclass(frozen=True)
class NativeResearchOperation:
    kind: str
    label: str
    summary: str
    module: str
    runner: str
    bindings: dict[str, dict[str, Any]]
    options: dict[str, dict[str, Any]]
    assumptions: tuple[str, ...]
    optional_bindings: tuple[str, ...] = ()
    adapter: str | None = None

    def schema(self) -> dict[str, Any]:
        return deepcopy({
            "type": "object",
            "required": ["operation_id", "input_mode", "column_bindings", "options"],
            "additionalProperties": False,
            "properties": {
                "operation_id": {"type": "string"},
                "input_mode": {"const": "frame"},
                "column_bindings": {
                    "type": "object", "properties": self.bindings, "additionalProperties": False,
                    "required": [name for name in self.bindings if name not in self.optional_bindings],
                },
                "options": {
                    "type": "object", "properties": self.options, "additionalProperties": False,
                    "required": [name for name, option in self.options.items() if "default" not in option],
                },
            },
        })


def _column(title: str) -> dict[str, Any]:
    return {"type": "string", "minLength": 1, "title": title}


def _columns(title: str, maximum: int) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string", "minLength": 1},
            "minItems": 1, "maxItems": maximum, "uniqueItems": True, "title": title}


_TIME_BINDINGS = {"time_col": _column("Time"), "outcome": _column("Observed series")}
_FORECAST_OPTIONS = {
    "forecast_periods": {"type": "integer", "minimum": 1, "maximum": 200, "default": 1},
    "holdout_periods": {"type": "integer", "minimum": 0, "maximum": 200, "default": 0},
    "confidence_level": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1, "default": 0.95,
                         "title": "Predictive interval level"},
}
_HOLT_WINTERS_OPTIONS = {
    "season_period": {"type": "integer", "minimum": 2, "maximum": 366, "title": "Season length (periods)"},
    "beta": {"type": "number", "minimum": 0, "maximum": 1, "title": "Trend smoothing (beta)"},
    "gamma": {"type": "number", "minimum": 0, "maximum": 1, "title": "Seasonal smoothing (gamma)"},
    "forecast_periods": _FORECAST_OPTIONS["forecast_periods"],
    "confidence_level": _FORECAST_OPTIONS["confidence_level"],
}
_HOLT_WINTERS_ASSUMPTIONS = (
    "Complete regular time grid with at least three full seasonal cycles.",
    "Additive trend and seasonality, with two warmup seasons and no damping.",
    "Normal prediction intervals use centered one-step innovation variance and condition on fitted states and smoothing.",
)
_PREDICTOR_BINDINGS = {
    "outcome": _column("Outcome"), "predictors": _columns("Predictors", 512),
    "time_col": _column("Time (optional)"),
}
_HOLDOUT_FRACTION = {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1, "default": 0.2}
_PREDICTION_ASSUMPTIONS = (
    "The training prefix supplies all scaling and fit parameters. The test suffix supplies evaluation only.",
    "Specify time to evaluate a chronological split. An omitted time column uses the persisted row order.",
    "Predictive coefficients do not supply causal effects or inferential p-values.",
)
_REPLAY_BINDINGS = {
    "signal_time_col": _column("Signal time"), "execution_time_col": _column("Execution time"),
    "end_time_col": _column("Holding-period end time"),
    "return_columns": _columns("Asset return columns, in order", 32),
    "weight_columns": _columns("Target weight columns, in the same asset order", 32),
}
_REPLAY_OPTIONS = {
    "transaction_cost_bps": {"type": "number", "minimum": 0, "exclusiveMaximum": 10_000,
                             "title": "Linear trading cost (basis points)"},
    "initial_equity": {"type": "number", "exclusiveMinimum": 0, "title": "Initial portfolio equity"},
}
_REPLAY_ASSUMPTIONS = (
    "Replay assumes full simulated fills, long-only risky assets, and cash with zero return.",
    "Return columns are simple holding-period returns. Weights are fractions paired by column order.",
    "Contiguous intervals and signal times are checked. Input timestamps alone do not establish data vintage or trading feasibility.",
)


NATIVE_RESEARCH_OPERATIONS = {
    "time_series.correlogram": NativeResearchOperation(
        kind="pack", label="ACF and PACF", module="time_series", runner="run_correlogram",
        summary="Inspect native sample autocorrelation and partial autocorrelation before choosing lag orders.",
        bindings=_TIME_BINDINGS,
        options={"max_lag": {"type": "integer", "minimum": 1, "maximum": 200, "default": 1,
                             "title": "Maximum lag (periods)"}},
        assumptions=(
            "Use a complete, regular time series. Treat lag patterns as descriptive under weak stationarity.",
            "ACF uses common-n autocovariances around the sample mean; PACF uses Yule–Walker recursion.",
            "No significance bands or stationarity test are computed by this operation.",
        ),
    ),
    "time_series.native_arima": NativeResearchOperation(
        kind="pack", label="ARIMA forecast (Rust)", module="time_series", runner="run_arima",
        summary="Fit a nonseasonal Gaussian AR, MA, ARMA or ARIMA and check forecasts against an optional held-out suffix.",
        bindings=_TIME_BINDINGS,
        options={
            "ar_order": {"type": "integer", "minimum": 0, "maximum": 5, "default": 1, "title": "AR order (p)"},
            "differences": {"type": "integer", "minimum": 0, "maximum": 2, "default": 0, "title": "Differences (d)"},
            "ma_order": {"type": "integer", "minimum": 0, "maximum": 5, "default": 0, "title": "MA order (q)"},
            "deterministic": {"type": "string", "enum": ["none", "mean", "drift"], "default": "none",
                              "title": "Deterministic term (mean for d=0, drift for d=1)"},
            **_FORECAST_OPTIONS,
        },
        assumptions=(
            "Regular ordered time. Missing outcomes keep their time positions. Differencing uses diffuse level anchors.",
            "Gaussian innovations likelihood with stationary AR and invertible MA dynamics. The combined order p+q is at most six.",
            "Prediction intervals condition on fitted parameters.",
            "The holdout uses a fit to the training prefix; future forecasts use the full series.",
            "Paired correlations of standardized innovations are descriptive residual checks.",
        ),
    ),
    "time_series.native_sarima": NativeResearchOperation(
        kind="pack", label="Seasonal ARIMA forecast (Rust)", module="time_series", runner="run_sarima",
        summary="Fit a Gaussian multiplicative seasonal ARIMA with residual checks and an optional fixed-origin holdout.",
        bindings=_TIME_BINDINGS,
        options={
            "ar_order": {"type": "integer", "minimum": 0, "maximum": 3, "default": 1, "title": "AR order (p)"},
            "differences": {"type": "integer", "minimum": 0, "maximum": 2, "default": 0, "title": "Differences (d)"},
            "ma_order": {"type": "integer", "minimum": 0, "maximum": 3, "default": 0, "title": "MA order (q)"},
            "seasonal_ar_order": {"type": "integer", "minimum": 0, "maximum": 1, "default": 0, "title": "Seasonal AR order (P)"},
            "seasonal_differences": {"type": "integer", "minimum": 0, "maximum": 1, "default": 1, "title": "Seasonal differences (D)"},
            "seasonal_ma_order": {"type": "integer", "minimum": 0, "maximum": 1, "default": 0, "title": "Seasonal MA order (Q)"},
            "seasonal_period": {"type": "integer", "minimum": 2, "maximum": 12, "title": "Season length (periods)"},
            "deterministic": {"type": "string", "enum": ["none", "mean", "drift"], "default": "none",
                              "title": "Deterministic term (mean for d+D=0, drift for d+D=1)"},
            **_FORECAST_OPTIONS,
        },
        assumptions=(
            "Regular ordered time. Seasonal differencing requires a complete initial block of d + D × season length rows.",
            "The Gaussian likelihood uses stationary AR and invertible MA factors. Combined dynamic order is at most four.",
            "Prediction intervals condition on fitted parameters.",
            "The holdout uses training data only and compares against the last observed training value for each seasonal phase.",
            "Paired correlations of standardized innovations are descriptive residual checks.",
        ),
    ),
    "time_series.holt_winters_additive": NativeResearchOperation(
        kind="pack", label="Additive Holt-Winters (Rust)", module="time_series", adapter="time_series_ets",
        runner="run_holt_winters", bindings=_TIME_BINDINGS,
        summary="Forecast a regular seasonal series with additive Holt-Winters at supplied smoothing parameters.",
        options={**_HOLT_WINTERS_OPTIONS,
                 "alpha": {"type": "number", "exclusiveMinimum": 0, "maximum": 1, "title": "Level smoothing (alpha)"}},
        assumptions=_HOLT_WINTERS_ASSUMPTIONS,
    ),
    "time_series.holt_winters_fit_alpha": NativeResearchOperation(
        kind="pack", label="Holt-Winters with holdout (Rust)", module="time_series", adapter="time_series_ets",
        runner="run_holt_winters_fit_alpha", bindings=_TIME_BINDINGS,
        summary="Select additive Holt-Winters level smoothing on the training prefix, then score the untouched holdout.",
        options={**_HOLT_WINTERS_OPTIONS, "holdout_periods": {
            "type": "integer", "minimum": 1, "maximum": 200, "title": "Holdout periods",
        }},
        assumptions=(*_HOLT_WINTERS_ASSUMPTIONS,
                     "Alpha minimizes training SSE over 0.05 through 1.00 in increments of 0.05; beta and gamma are fixed.",
                     "Future forecasts update states with the observed suffix at the selected alpha, without retuning it."),
    ),
    "time_series.native_volatility": NativeResearchOperation(
        kind="pack", label="ARCH and GARCH volatility (Rust)", module="time_series", adapter="volatility",
        runner="run_volatility", bindings={"time_col": _column("Time"), "outcome": _column("Zero-mean returns or residuals")},
        summary="Fit ARCH(1), GARCH(1,1), or GJR-GARCH(1,1,1) and forecast conditional innovation variance.",
        options={
            "family": {"type": "string", "enum": ["arch_1", "garch_1_1", "gjr_garch_1_1_1"],
                       "default": "garch_1_1", "title": "Volatility model"},
            "forecast_periods": _FORECAST_OPTIONS["forecast_periods"],
            "holdout_periods": _FORECAST_OPTIONS["holdout_periods"],
        },
        assumptions=(
            "Complete regular return or residual series with mean fixed at zero.",
            "Conditional Gaussian maximum likelihood with constrained persistence. Active boundaries are reported.",
            "Holdout forecasts are one-step ahead and update with the previous observed shock using training-only parameters.",
            "Future values are conditional variances in squared input units.",
        ),
    ),
    "time_series.local_level": NativeResearchOperation(
        kind="pack", label="Local-level forecast", module="time_series", runner="run_local_level",
        summary="Filter a regular series and forecast with a Rust local-level Gaussian model.",
        bindings=_TIME_BINDINGS,
        options={
            "process_variance": {"type": "number", "minimum": 0, "title": "Level innovation variance (Q)"},
            "observation_variance": {"type": "number", "exclusiveMinimum": 0, "title": "Observation noise variance (R)"},
            "initial_mean": {"type": "number", "title": "Prior level mean"},
            "initial_variance": {"type": "number", "minimum": 0, "title": "Prior level variance"},
            **_FORECAST_OPTIONS,
        },
        assumptions=(
            "Equally spaced observations of a scalar random-walk level with independent Gaussian errors.",
            "Parameters and initialization are fixed by the request. Intervals are conditional on these choices.",
            "An enabled holdout is predicted from a fixed training origin. Missing measurements still advance time.",
        ),
    ),
    "time_series.local_level_fit": NativeResearchOperation(
        kind="pack", label="Local-level fit", module="time_series", runner="run_local_level_fit",
        summary="Estimate the common noise scale of a local-level Gaussian model in Rust at a declared Q/R ratio.",
        bindings=_TIME_BINDINGS,
        options={
            "variance_ratio": {"type": "number", "minimum": 0, "title": "Process to observation variance ratio (Q/R)"},
            "initial_mean": {"type": "number", "title": "Prior level mean"},
            "relative_initial_variance": {"type": "number", "minimum": 0, "title": "Prior variance relative to observation variance"},
            **_FORECAST_OPTIONS,
        },
        assumptions=(
            "Equally spaced observations of a scalar random-walk level with independent Gaussian errors.",
            "The common scale is estimated by Gaussian likelihood on training data at the declared fixed variance ratios.",
            "Predictive intervals are conditional on the fitted parameters and exclude parameter uncertainty.",
        ),
    ),
    "prediction.native_ridge": NativeResearchOperation(
        kind="prediction_model", label="Ridge with holdout", module="ridge", runner="run_ridge",
        summary="Fit C++ Ridge with an unpenalized intercept and evaluate a reserved suffix against a mean baseline.",
        bindings=_PREDICTOR_BINDINGS,
        optional_bindings=("time_col",),
        options={
            "alpha": {"type": "number", "exclusiveMinimum": 0, "default": 1.0},
            "holdout_fraction": _HOLDOUT_FRACTION,
        },
        assumptions=_PREDICTION_ASSUMPTIONS,
    ),
    "prediction.native_elastic_net": NativeResearchOperation(
        kind="prediction_model", label="Elastic Net with holdout", module="ridge", runner="run_elastic_net",
        summary="Fit C++ Elastic Net with a certified first-order convergence check and a reserved test suffix.",
        bindings={**_PREDICTOR_BINDINGS, "predictors": _columns("Predictors", 128)},
        optional_bindings=("time_col",),
        options={
            "alpha": {"type": "number", "exclusiveMinimum": 0, "title": "Penalty scale (mean squared loss)"},
            "l1_ratio": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1,
                         "title": "L1 penalty share"},
            "holdout_fraction": _HOLDOUT_FRACTION,
        },
        assumptions=(*_PREDICTION_ASSUMPTIONS, "The penalty combines L1 and L2 with both components strictly positive."),
    ),
    "prediction.native_logistic": NativeResearchOperation(
        kind="prediction_model", label="Logistic classification with holdout", module="ridge", runner="run_logistic",
        summary="Fit native L2-penalized binary probabilities and evaluate them against the training prevalence.",
        bindings={**_PREDICTOR_BINDINGS, "outcome": _column("Binary outcome (0 or 1)"),
                  "predictors": _columns("Predictors", 64)},
        optional_bindings=("time_col",),
        options={
            "alpha": {"type": "number", "minimum": 1e-6, "maximum": 1e6, "default": 1.0,
                      "title": "L2 penalty scale (mean log loss)"},
            "holdout_fraction": _HOLDOUT_FRACTION,
        },
        assumptions=(*_PREDICTION_ASSUMPTIONS,
                     "Numeric labels are 0 or 1. The training set must contain both classes.",
                     "Accuracy uses a 0.5 probability threshold. ROC AUC requires both holdout classes."),
    ),
    "quant.rolling_risk": NativeResearchOperation(
        kind="pack", label="Rolling asset risk", module="quant_replay", runner="run_rolling_risk",
        summary="Calculate native rolling volatility and latest-window covariance from aligned dated returns.",
        bindings={"time_col": _column("Return availability time"), "return_columns": _columns("Asset returns", 32)},
        options={"window": {"type": "integer", "minimum": 2, "maximum": 2048, "title": "Window observations"}},
        assumptions=(
            "Rows are ordered by the supplied availability time, with complete aligned observations.",
            "Volatility and sample covariance use n−1 and are reported in the input return frequency.",
            "Input timestamps alone do not verify data vintages.",
        ),
    ),
    "quant.replay": NativeResearchOperation(
        kind="pack", label="Portfolio replay", module="quant_replay", runner="run_replay",
        summary="Replay a simulated long-only allocation in Rust with explicit signal timing and trading costs.",
        bindings=_REPLAY_BINDINGS,
        options=_REPLAY_OPTIONS,
        assumptions=_REPLAY_ASSUMPTIONS,
    ),
    "quant.replay_tail_risk": NativeResearchOperation(
        kind="pack", label="Historical portfolio tail risk", module="quant_replay", runner="run_replay_tail_risk",
        summary="Measure realized historical VaR and expected shortfall from fee-inclusive simulated returns.",
        bindings=_REPLAY_BINDINGS,
        options={
            **_REPLAY_OPTIONS,
            "window": {"type": "integer", "minimum": 2, "maximum": 2048, "title": "Trailing window (periods)"},
            "confidence_bps": {"type": "integer", "minimum": 1, "maximum": 9999, "default": 9500,
                               "title": "Confidence level (basis points)"},
            "end_period": {"type": "integer", "minimum": 0, "maximum": 10_000, "default": 0,
                           "title": "Last completed period (0 uses the final row)"},
        },
        assumptions=(*_REPLAY_ASSUMPTIONS,
                     "The window ends at the selected completed period. Positive values denote losses.",
                     "VaR is the inverse empirical loss CDF. Expected shortfall averages the worst tail with fractional boundary weighting.",
                     "This is a descriptive, per-period estimate from the simulated history."),
    ),
}


_RESULT_OPERATION_TOKENS = {operation.replace(".", "_"): operation for operation in NATIVE_RESEARCH_OPERATIONS}


def native_result_operation(artifact_id: str) -> str | None:
    prefix = "workflow_capability_"
    if artifact_id.startswith(prefix):
        return _RESULT_OPERATION_TOKENS.get(artifact_id[len(prefix):].rsplit("_", 2)[0])
    return None


def read_native_result_bytes(run_root: Path, entry: dict, path: Path, operation: str) -> bytes | None:
    """Read the bytes attested by both the artifact registry and its result node."""
    from .lineage.node_write_validation import _read_indexed_node_hash

    digest = entry.get("sha256")
    if (entry.get("artifact_type") != "workflow_capability_result" or entry.get("step") != operation
            or not isinstance(digest, str) or path.suffix != ".json"):
        return None
    try:
        if digest != _read_indexed_node_hash(run_root, f"native-result:{entry['artifact_id']}"):
            return None
        with path.open("rb") as stream:
            raw = stream.read(16_000_001)
    except (OSError, ValueError):
        return None
    return raw if len(raw) <= 16_000_000 and sha256(raw).hexdigest() == digest else None


def validate_native_research_size(operation_id: str, spec: Mapping[str, Any], rows: int) -> None:
    """Check row bounds on a validated step before touching data values or the engine."""
    declaration = NATIVE_RESEARCH_OPERATIONS[operation_id]
    options = spec["options"]
    if operation_id == "time_series.correlogram":
        from .native_time_series import validate_correlogram_size

        validate_correlogram_size(rows, options.get("max_lag", declaration.options["max_lag"]["default"]))
    elif operation_id == "time_series.native_arima":
        from .native_time_series import validate_arima_size

        names = ("ar_order", "differences", "ma_order", "deterministic", "holdout_periods")
        validate_arima_size(rows, *(options.get(name, declaration.options[name]["default"]) for name in names))
    elif operation_id == "time_series.native_sarima":
        from .native_time_series import validate_sarima_size

        names = ("ar_order", "differences", "ma_order", "seasonal_ar_order", "seasonal_differences",
                 "seasonal_ma_order", "seasonal_period", "deterministic", "holdout_periods")
        validate_sarima_size(rows, *(options.get(name, declaration.options[name].get("default")) for name in names))
    elif operation_id in {"time_series.holt_winters_additive", "time_series.holt_winters_fit_alpha"}:
        from .native_time_series_ets import validate_holt_winters_size

        validate_holt_winters_size(rows, options["season_period"], options.get("holdout_periods", 0))
    elif operation_id == "time_series.native_volatility":
        from .native_volatility import validate_volatility_size

        validate_volatility_size(rows, options.get("holdout_periods", declaration.options["holdout_periods"]["default"]))
    elif declaration.module == "time_series":
        from .native_time_series import validate_local_level_holdout, validate_local_level_rows

        holdout = options.get("holdout_periods", declaration.options["holdout_periods"]["default"])
        validate_local_level_rows(rows)
        validate_local_level_holdout(rows, holdout, fit_scale=operation_id == "time_series.local_level_fit")
    elif declaration.module == "ridge":
        from .native_ridge import nominal_training_rows, validate_prediction_size

        columns = len(spec["column_bindings"]["predictors"])
        holdout = options.get("holdout_fraction", declaration.options["holdout_fraction"]["default"])
        if operation_id == "prediction.native_logistic":
            from .native_ridge import validate_logistic_size

            validate_logistic_size(rows, columns)
        else:
            validate_prediction_size(rows, columns, elastic_net=operation_id == "prediction.native_elastic_net")
        nominal_training_rows(rows, holdout)
    elif operation_id == "quant.replay":
        from .native_quant_replay import validate_replay_rows

        validate_replay_rows(rows)
    elif operation_id == "quant.rolling_risk":
        from .native_quant_replay import validate_risk_rows, validate_risk_window

        validate_risk_rows(rows)
        validate_risk_window(rows, options["window"])
    elif operation_id == "quant.replay_tail_risk":
        from .native_quant_replay import validate_tail_risk_window

        validate_tail_risk_window(rows, options["window"], options.get("end_period", 0))


def compute_native_research(frame, request):
    """Invoke the named built-in adapter and separate locally displayed detail."""
    operation_id = request["operation_id"]
    declaration = NATIVE_RESEARCH_OPERATIONS[operation_id]
    bindings = request["column_bindings"]
    run = getattr(import_module(f".native_{declaration.adapter or declaration.module}", __package__), declaration.runner)
    check_cancellation()
    result = run(frame, **bindings, **request["options"])
    check_cancellation()
    local = None
    if operation_id == "time_series.correlogram":
        correlogram = {key: result.pop(key) for key in ("lags", "acf", "pacf")}
        local = {"correlogram": correlogram}
        result["metrics"] = {"lag_one_acf": correlogram["acf"][1], "lag_one_pacf": correlogram["pacf"][1]}
    elif declaration.module == "time_series":
        fit = dict(result["fit"])
        forecast = result["forecast"]
        variance_only = operation_id == "time_series.native_volatility"
        forecast_key = "variance_forecast" if variance_only else "forecast"
        local = {forecast_key: forecast}
        if operation_id in {"time_series.native_arima", "time_series.native_sarima"}:
            diagnostics = fit["diagnostics"]
            local["innovation_lag_correlations"] = diagnostics["paired_lag_correlations"]
            fit["diagnostics"] = {
                "standardized_innovation_mean": diagnostics["standardized_innovation_mean"],
                "standardized_innovation_rms": diagnostics["standardized_innovation_rms"],
                "lag_one": local["innovation_lag_correlations"][0],
            }
        elif not variance_only:
            local["trace"] = fit.pop("trace")
        if operation_id == "time_series.holt_winters_fit_alpha":
            local["alpha_grid_sse"] = result["estimation"].pop("alpha_grid_sse")
        holdout = result["holdout"]
        if holdout is not None:
            local["holdout_variance" if variance_only else "holdout_forecast"] = holdout["forecast"]
            local["holdout_origin_time"] = holdout["origin_time"]
            holdout = {key: value for key, value in holdout.items() if key not in {"forecast", "origin_time"}}
        fields = ("variance",) if variance_only else ("mean", "lower", "upper")
        result = {
            **result, "fit": fit, "holdout": holdout,
            "forecast": {
                "steps": request["options"]["forecast_periods"],
                "first": {key: forecast[key][0] for key in fields},
                "last": {key: forecast[key][-1] for key in fields},
            },
        }
    elif declaration.module == "ridge":
        split = dict(result["split"])
        local = {
            "split_times": {key: split.pop(key) for key in ("train_last_time", "test_first_time")},
            "prediction_basis": result.pop("prediction_basis"),
        }
        result["split"] = split
    elif declaration.module == "quant_replay":
        local_fields = {
            "quant.rolling_risk": ("series", "latest_covariance"),
            "quant.replay": ("series",),
            "quant.replay_tail_risk": ("tail_window",),
        }[operation_id]
        local = {key: result[key] for key in local_fields}
        result = {**{key: value for key, value in result.items() if key not in (*local_fields, "assumptions")},
                  "policy": result["assumptions"]}
    return {**result, "operation_id": operation_id, "n_rows": len(frame),
            "assumptions": list(declaration.assumptions)}, local


def native_result_caption(result: dict[str, Any]) -> str:
    operation_id = result["operation_id"]
    if operation_id == "time_series.correlogram":
        return f"{result['policy']['outcome']} · {result['n_observations']:,} observed · {result['policy']['max_lag']} lags"
    if operation_id.startswith("time_series."):
        return f"{result['policy']['outcome']} · {result['fit']['n_observed']:,} observed · {result['forecast']['steps']} forecast periods"
    if operation_id == "prediction.native_logistic":
        return f"{result['outcome']} · {result['split']['test_rows']:,} test rows · log loss {result['metrics']['log_loss']:.4g}"
    if operation_id.startswith("prediction."):
        return f"{result['outcome']} · {result['split']['test_rows']:,} test rows · RMSE {result['metrics']['rmse']:.4g}"
    if operation_id == "quant.replay":
        return f"{result['inputs']['asset_count']} assets · {result['n_rows']:,} periods · {result['metrics']['cumulative_net_return']:+.2%} net"
    if operation_id == "quant.replay_tail_risk":
        return f"{result['metrics']['window']:,} periods · VaR {result['metrics']['value_at_risk']:.2%} · ES {result['metrics']['expected_shortfall']:.2%}"
    return f"{result['inputs']['asset_count']} assets · {result['metrics']['complete_windows']:,} complete risk windows"
