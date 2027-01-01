"""Shared request/result types, binding checks and option helpers for P7 pack adapters."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Final, TypeAlias

import numpy as np
import pandas as pd

from ...contracts.model.result_versions import recorded_fit_policy
from ...data_v2 import all_finite
from ...statistical_test_values import require_real_values
from ...research_contracts import P7PackAdapterError, require_pack_columns as _require_columns


Request: TypeAlias = Mapping[str, object]


Result: TypeAlias = Mapping[str, object]


ColumnExtractor: TypeAlias = Callable[[Request], tuple[str, ...]]


RequestValidator: TypeAlias = Callable[[Request], Request]


Executor: TypeAlias = Callable[[pd.DataFrame | None, Request], Result]


ResultValidator: TypeAlias = Callable[[Result], None]


FrameRequestValidator: TypeAlias = Callable[[pd.DataFrame | None, Request], None]


_MISSING: Final = object()


_COMMON_REQUEST_FIELDS = frozenset(
    {"operation_id", "input_mode", "column_bindings", "options"}
)


_RAW_REQUEST_KEYS = frozenset(
    {
        "raw_data",
        "raw_rows",
        "raw_values",
        "callback",
        "callable",
        "formula",
        "expression",
        "eval",
        "python",
        "shell",
        "command",
        "import_path",
        "path",
        "file_path",
        "source_path",
    }
)


def _request_parts(request: Request) -> tuple[str, Mapping[str, object], Mapping[str, object]]:
    if not isinstance(request, Mapping):
        raise P7PackAdapterError("P7 pack request must be an object")
    unknown = set(request) - _COMMON_REQUEST_FIELDS
    if unknown:
        raise P7PackAdapterError(
            "P7 pack request contains unknown field(s): " + ", ".join(sorted(unknown))
        )
    operation_id = request.get("operation_id")
    if type(operation_id) is not str or not operation_id:
        raise P7PackAdapterError("P7 pack request operation_id must be non-empty")
    input_mode = request.get("input_mode")
    if input_mode not in {"frame", "typed"}:
        raise P7PackAdapterError("P7 pack request input_mode must be 'frame' or 'typed'")
    bindings = request.get("column_bindings")
    if not isinstance(bindings, Mapping):
        raise P7PackAdapterError("P7 pack request column_bindings must be an object")
    options = request.get("options", {})
    if not isinstance(options, Mapping):
        raise P7PackAdapterError("P7 pack request options must be an object")
    _reject_raw_fields(request)
    return operation_id, bindings, options


def _reject_raw_fields(value: object, path: str = "request") -> None:
    """Reject executable or path-like keys at every JSON nesting level."""

    if isinstance(value, Mapping):
        for key, nested in value.items():
            if isinstance(key, str) and key.lower() in _RAW_REQUEST_KEYS:
                raise P7PackAdapterError(
                    f"P7 pack request contains forbidden field: {path}.{key}"
                )
            _reject_raw_fields(nested, f"{path}.{key}")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        for index, nested in enumerate(value):
            _reject_raw_fields(nested, f"{path}[{index}]")


def validate_frame_request_passthrough(
    _frame: pd.DataFrame | None,
    _request: Request,
) -> None:
    """Default declaration for operations with no extra frame-shape preflight."""


def _frame(frame: pd.DataFrame | None) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame):
        raise P7PackAdapterError("P7 pack workflow execution requires a source DataFrame")
    if frame.columns.duplicated().any():
        raise P7PackAdapterError("P7 pack source DataFrame has duplicate columns")
    return frame


def _binding(bindings: Mapping[str, object], name: str) -> str:
    value = bindings.get(name)
    if type(value) is not str or not value:
        raise P7PackAdapterError(f"P7 pack binding {name} must be one column name")
    return value


def _binding_columns(bindings: Mapping[str, object], name: str) -> tuple[str, ...]:
    value = bindings.get(name)
    if isinstance(value, str):
        if not value:
            raise P7PackAdapterError(f"P7 pack binding {name} must not be empty")
        return (value,)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        columns = tuple(value)
        if not columns or any(type(item) is not str or not item for item in columns):
            raise P7PackAdapterError(
                f"P7 pack binding {name} must contain non-empty column names"
            )
        if len(set(columns)) != len(columns):
            raise P7PackAdapterError(f"P7 pack binding {name} contains duplicates")
        return columns
    raise P7PackAdapterError(f"P7 pack binding {name} must be a column-name list")


def count_table(frame, bindings, limit):
    from workbench.data_v2 import numeric_crosstab

    row, column = (frame[_binding(bindings, key)] for key in ("row", "column"))
    table = numeric_crosstab(row, column, max_levels=limit)
    if table is not None:
        return table
    complete = row.notna() & column.notna()
    if max(row[complete].nunique(), column[complete].nunique()) > limit:
        raise P7PackAdapterError(f"Contingency table exceeds the {limit} level limit. Select fewer categories.")
    return pd.crosstab(row, column)


def _options(request: Request) -> Mapping[str, object]:
    _operation_id, _bindings, options = _request_parts(request)
    return options


def _option(options: Mapping[str, object], name: str, default: object = _MISSING) -> object:
    if name in options:
        return options[name]
    if default is not _MISSING:
        return default
    raise P7PackAdapterError(f"P7 pack policy option is required: {name}")


_SCALARS = MappingProxyType({"integer": int, "number": float, "boolean": bool, "string": str})


def execute_frame_pack(frame, request, family, executors):
    source = _frame(frame)
    operation_id, bindings, options = _request_parts(request)
    _require_columns(source, bindings)
    executor = executors.get(operation_id)
    if executor is None:
        raise P7PackAdapterError(f"{family} adapter received unsupported operation: {operation_id}")
    return executor(operation_id, source, bindings, options)


def frame_call(method: Callable[..., Result], aliases=(), /, **defaults):
    """Bind only registered roles and options to a server-owned statistical function."""
    names = dict(aliases)

    def call(operation_id, source, bindings, options):
        from ..pack_registry import p7_request_schema

        schema = p7_request_schema(operation_id)
        if (defaults.keys() != schema.option_shapes.keys() - set(schema.required_options)
                or names.keys() - schema.binding_shapes.keys() or schema.optional_bindings):
            raise P7PackAdapterError(f"Align {operation_id} argument defaults and aliases with the request schema")
        arguments = {}
        for role, shape in schema.binding_shapes.items():
            key = names.get(role, role)
            if key in arguments or key in schema.option_shapes or shape not in {"column", "columns"}:
                raise P7PackAdapterError(f"Declare one distinct argument for each {operation_id} binding")
            extract = _binding if shape == "column" else _binding_columns
            arguments[key] = extract(bindings, role)
        for name, shape in schema.option_shapes.items():
            default = defaults.get(name, _MISSING)
            value = _option(options, name, default)
            convert = _SCALARS.get(shape) if default is not None else None
            arguments[name] = convert(value) if convert else value
        return method(source, **arguments)

    return call


def _bool_option(options: Mapping[str, object], name: str, default: bool = False) -> bool:
    value = _option(options, name, default)
    if type(value) is not bool:
        raise P7PackAdapterError(f"P7 pack option {name} must be boolean")
    return value


def intercept_options(options):
    enabled = _bool_option(options, "intercept", True)
    column = options.get("intercept_column", "const")
    if column is not None and type(column) is not str:
        raise P7PackAdapterError("intercept_column must be a string or null")
    if enabled and not column:
        raise P7PackAdapterError("Supply a non-empty intercept_column or omit it when intercept is true")
    return enabled, column


def _columns_for_request(request: Request, *, option_column_fields: tuple[str, ...] = ()) -> tuple[str, ...]:
    _operation_id, bindings, options = _request_parts(request)
    columns: list[str] = []
    for value in bindings.values():
        if isinstance(value, str):
            columns.append(value)
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            columns.extend(str(item) for item in value)
    for key in option_column_fields:
        column = options.get(key)
        if isinstance(column, str) and column:
            columns.append(column)
    return tuple(dict.fromkeys(columns))


def _result_operation(result: Result, operation_id: str) -> None:
    if result.get("operation_id") != operation_id:
        raise P7PackAdapterError(
            f"P7 adapter {operation_id} returned {result.get('operation_id')!r}"
        )


def _validate_envelope(result: Result, operation_id: str, validator: Callable[[Mapping[str, object]], object]) -> None:
    _result_operation(result, operation_id)
    try:
        validator(result)
    except Exception as exc:
        raise P7PackAdapterError(
            f"P7 adapter {operation_id} returned an invalid result envelope: {exc}"
        ) from exc


def _validate_from_dict(cls: type[object], result: Result, operation_id: str) -> None:
    _result_operation(result, operation_id)
    try:
        from_dict = getattr(cls, "from_dict")
        from_dict(result)
    except Exception as exc:
        raise P7PackAdapterError(
            f"P7 adapter {operation_id} returned an invalid result envelope: {exc}"
        ) from exc


def _row_matrix(frame: pd.DataFrame, columns: Sequence[str]) -> np.ndarray:
    try:
        values = frame.loc[:, list(columns)].to_numpy(dtype=float)
    except (TypeError, ValueError, OverflowError):
        for column in columns:
            _values(frame, column)
        raise P7PackAdapterError("Cannot convert the selected columns to a numeric matrix") from None
    if not all_finite(values):
        finite = np.isfinite(values)
        named = ", ".join(
            f"{column} ({count})" for column, count in zip(columns, (~finite).sum(axis=0).tolist()) if count
        )
        raise P7PackAdapterError(f"P7 pack numeric source contains non-finite values: {named}")
    return values


def _finite_series(series: pd.Series, message: str) -> np.ndarray:
    values = series.to_numpy(dtype=float)
    if not all_finite(values):
        raise P7PackAdapterError(message)
    return values


def _values(frame: pd.DataFrame, column: str) -> np.ndarray:
    try:
        return _finite_series(frame.loc[:, column], f"P7 pack numeric source contains non-finite values: {column}")
    except P7PackAdapterError:
        raise
    except (TypeError, ValueError, OverflowError):
        raise P7PackAdapterError(f"P7 pack source cannot be converted to numbers: {column}") from None


def validate_finite_roles(
    frame: pd.DataFrame | None, request: Request, *, roles: tuple[str, ...] | None = None,
) -> None:
    """Check the scalar inputs read by the executor with _values, one column at a time."""
    source = _frame(frame)
    _, bindings, options = _request_parts(request)
    _require_columns(source, bindings)
    names = bindings if roles is None else roles
    for column in dict.fromkeys(_binding(bindings, role) for role in names):
        if recorded_fit_policy(options) >= 7:
            require_real_values(source[column], column, P7PackAdapterError)
        _values(source, column)


def _mapping_options(options: Mapping[str, object], name: str) -> Mapping[str, object]:
    value = options.get(name)
    if not isinstance(value, Mapping):
        raise P7PackAdapterError(f"P7 pack option {name} must be an object")
    return value


def _no_columns(_request: Request) -> tuple[str, ...]:
    return ()


_generic_columns = _columns_for_request
