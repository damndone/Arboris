"""Spatial-autocorrelation and survival pack adapters."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType

import numpy as np
import pandas as pd

from .base import P7PackAdapterError, Request, Result, _binding, _binding_columns, _frame, _mapping_options, _request_parts, _require_columns, _row_matrix, _validate_declared_bindings, _values


def validate_spatial_request(request: Request) -> Request:
    return _validate_declared_bindings(request)


def execute_spatial(frame: pd.DataFrame | None, request: Request) -> Result:
    source = _frame(frame)
    operation_id, bindings, options = _request_parts(request)
    _require_columns(source, bindings)
    weight_columns = _binding_columns(bindings, "weights")
    weights = _row_matrix(source, weight_columns)
    values = _values(source, _binding(bindings, "values"))
    weight_policy = _mapping_options(options, "weight_policy")
    permutation_policy = _mapping_options(options, "permutation_policy")
    kwargs = {
        "weight_policy": weight_policy,
        "permutation_policy": permutation_policy,
    }
    try:
        return _SPATIAL_EXECUTORS[operation_id](values, weights, kwargs)
    except KeyError as exc:
        raise P7PackAdapterError(
            f"spatial adapter received unsupported operation: {operation_id}"
        ) from exc


def _execute_spatial_moran(
    values: np.ndarray, weights: np.ndarray, kwargs: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.spatial_statistics import run_moran_i

    return run_moran_i(values, weights, **dict(kwargs))


def _execute_spatial_geary(
    values: np.ndarray, weights: np.ndarray, kwargs: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.spatial_statistics import run_geary_c

    return run_geary_c(values, weights, **dict(kwargs))


def _execute_spatial_getis(
    values: np.ndarray, weights: np.ndarray, kwargs: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.spatial_statistics import run_getis_ord_g

    return run_getis_ord_g(values, weights, **dict(kwargs))


_SPATIAL_EXECUTORS: Mapping[
    str, Callable[[np.ndarray, np.ndarray, Mapping[str, object]], Result]
] = MappingProxyType(
    {
        "spatial.moran_i": _execute_spatial_moran,
        "spatial.geary_c": _execute_spatial_geary,
        "spatial.getis_ord_g": _execute_spatial_getis,
    }
)


def validate_survival_request(request: Request) -> Request:
    return _validate_declared_bindings(request)


def _survival_input(frame, request):
    operation_id, bindings, options = _request_parts(request)
    _require_columns(frame, bindings)
    return operation_id, {
        "duration_column": _binding(bindings, "duration"),
        "event_column": _binding(bindings, "event"),
        "entry_column": (
            _binding(bindings, "entry") if bindings.get("entry") is not None else None
        ),
        "group_column": (
            _binding(bindings, "group") if bindings.get("group") is not None else None
        ),
        **dict(options),
    }


def validate_survival_inputs(frame, request):
    from workbench.engine.packs.survival_analysis import prepare_curve, prepare_log_rank

    op, kwargs = _survival_input(frame, request)
    if op == "survival.log_rank":
        prepare_log_rank(frame, **kwargs)
        return
    prepare_curve(frame, required_tau=op == "survival.rmst", **kwargs)


def execute_survival(frame: pd.DataFrame | None, request: Request) -> Result:
    from workbench.engine.packs.survival_analysis import run_survival_operation

    source = _frame(frame)
    operation_id, request_options = _survival_input(source, request)
    return run_survival_operation(operation_id, source, request_options)
