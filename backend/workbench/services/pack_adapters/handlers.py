"""Binding each pack operation to its request validator, executor and result validator."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from types import MappingProxyType

import pandas as pd

from ...contracts.pack_families import P7_FAMILY_DECLARATIONS
from .base import (
    ColumnExtractor, Executor, FrameRequestValidator, P7PackAdapterError, Request, Result, ResultValidator,
    _generic_columns, _no_columns, _request_parts, validate_finite_roles, validate_frame_request_passthrough,
)
from .models import (
    check_iv, execute_categorical, execute_glm, execute_iv, execute_matching, execute_meta, execute_treatment_effects,
    validate_categorical_inputs, validate_glm_inputs, validate_iv_inputs, validate_matching_inputs, validate_meta_inputs,
    validate_treatment_effects_inputs,
)
from .diagnostics import (
    check_diagnostic_metadata, execute_diagnostics, execute_missing, validate_diagnostics_inputs,
    validate_missing_profile, validate_rubin_inputs,
)
from .comparisons import (
    _GROUP_VALUE_CHECK, _NONPARAMETRIC_INPUT_CHECKS, check_nonparametric, check_resampling,
    execute_multiple_comparisons, execute_nonparametric, execute_repeated_measures, execute_resampling,
    execute_roc, validate_repeated_inputs,
)
from .multivariate import (
    execute_multivariate, validate_multivariate_inputs,
)
from .spatial_survival import (
    execute_spatial, execute_survival, validate_survival_inputs,
)
from .synthetic_power import (
    check_synthetic, execute_power, execute_synthetic, validate_power_inputs,
    validate_synthetic_frame_request,
)
from .time_series import (
    execute_time_series, validate_time_series_inputs,
)
from .results import (
    P7OperationHandler, _validate_categorical_result, _validate_diagnostics_result, _validate_glm_result,
    _validate_iv_result, _validate_matching_result, _validate_meta_result, _validate_missing_result,
    _validate_multiple_comparisons_result, _validate_multivariate_result, _validate_nonparametric_result,
    _validate_power_result, _validate_repeated_result, _validate_resampling_result, _validate_roc_result,
    _validate_spatial_result, _validate_survival_result, _validate_synthetic_result,
    _validate_time_series_result, _validate_treatment_effects_result,
)

_BoundedChecks = FrameRequestValidator | Mapping[str, FrameRequestValidator]
_MethodCheck = Callable[[str, Mapping[str, object], Mapping[str, object]], None]


@dataclass(frozen=True)
class _FamilyHooks:
    execute: Executor
    result: ResultValidator
    inputs: _BoundedChecks | None = None
    frame: FrameRequestValidator = validate_frame_request_passthrough
    check: _MethodCheck | None = None


@dataclass(frozen=True, slots=True)
class DeclaredRequest:
    operation_id: str
    input_mode: str
    check: _MethodCheck | None

    def __call__(self, request: Request) -> Request:
        from ..pack_registry import p7_request_schema

        return self.validate(request, p7_request_schema(self.operation_id))

    def validate(self, request: Request, schema) -> Request:
        operation, bindings, options = _request_parts(request)
        if operation != self.operation_id:
            raise P7PackAdapterError(f"P7 operation handler {self.operation_id!r} received operation_id={operation!r}")
        if request.get("input_mode") != self.input_mode:
            raise P7PackAdapterError(f"{operation} requires input_mode={self.input_mode!r}")
        schema.validate(request)
        if self.check:
            self.check(operation, bindings, options)
        return request


def _bound_handler(operation_id: str, input_mode: str, hooks: _FamilyHooks) -> P7OperationHandler:
    """Bind identity once so a family cannot silently handle another operation."""

    def check_identity(payload, kind="request"):
        if payload.get("operation_id") != operation_id:
            raise P7PackAdapterError(
                f"P7 operation handler {operation_id!r} received "
                f"{kind} operation_id={payload.get('operation_id')!r}"
            )

    def execute_handler(frame: pd.DataFrame | None, request: Request) -> Result:
        check_identity(request)
        return hooks.execute(frame, request)

    def result_handler(result: Result) -> None:
        check_identity(result, "result")
        hooks.result(result)

    def frame_handler(frame: pd.DataFrame | None, request: Request) -> None:
        check_identity(request)
        hooks.frame(frame, request)

    return P7OperationHandler(
        validate_request=DeclaredRequest(operation_id, input_mode, hooks.check),
        execute=execute_handler,
        validate_result=result_handler,
        validate_frame_request=frame_handler,
        has_frame_preflight=hooks.frame is not validate_frame_request_passthrough,
    )


_FAMILY_HANDLER_SPECS = {
    "categorical": _FamilyHooks(execute_categorical,
        _validate_categorical_result, validate_categorical_inputs),
    "glm_extensions": _FamilyHooks(execute_glm,
        _validate_glm_result, validate_glm_inputs),
    "iv_gmm": _FamilyHooks(execute_iv,
        _validate_iv_result, validate_iv_inputs, check=check_iv),
    "treatment_effects": _FamilyHooks(execute_treatment_effects,
        _validate_treatment_effects_result, validate_treatment_effects_inputs),
    "matching": _FamilyHooks(execute_matching,
        _validate_matching_result, validate_matching_inputs),
    "meta_analysis": _FamilyHooks(execute_meta,
        _validate_meta_result, validate_meta_inputs),
    "missing_data": _FamilyHooks(execute_missing,
        _validate_missing_result, {"missingness.profile": validate_missing_profile, "missing_data.rubin_pool": validate_rubin_inputs}),
    "model_diagnostics": _FamilyHooks(execute_diagnostics,
        _validate_diagnostics_result, validate_diagnostics_inputs, check=check_diagnostic_metadata),
    "multiple_comparisons": _FamilyHooks(execute_multiple_comparisons,
        _validate_multiple_comparisons_result, _GROUP_VALUE_CHECK),
    "multivariate": _FamilyHooks(execute_multivariate,
        _validate_multivariate_result, validate_multivariate_inputs),
    "nonparametric": _FamilyHooks(execute_nonparametric,
        _validate_nonparametric_result, _NONPARAMETRIC_INPUT_CHECKS, check=check_nonparametric),
    "power_analysis": _FamilyHooks(execute_power,
        _validate_power_result, validate_power_inputs),
    "repeated_measures_anova": _FamilyHooks(execute_repeated_measures,
        _validate_repeated_result, validate_repeated_inputs),
    "resampling": _FamilyHooks(execute_resampling,
        _validate_resampling_result, validate_finite_roles, check=check_resampling),
    "roc_diagnostics": _FamilyHooks(execute_roc,
        _validate_roc_result, partial(validate_finite_roles, roles=("scores",))),
    "spatial_statistics": _FamilyHooks(execute_spatial,
        _validate_spatial_result, partial(validate_finite_roles, roles=("values",))),
    "survival_analysis": _FamilyHooks(execute_survival,
        _validate_survival_result, validate_survival_inputs),
    "synthetic_control": _FamilyHooks(execute_synthetic,
        _validate_synthetic_result, frame=validate_synthetic_frame_request, check=check_synthetic),
    "time_series": _FamilyHooks(execute_time_series,
        _validate_time_series_result, validate_time_series_inputs),
}


def build_p7_family_handler_maps(declarations=None) -> Mapping[str, Mapping[str, P7OperationHandler]]:
    """Project family handlers from the registry's live declarations."""

    if declarations is None:
        from ..pack_registry import P7_FAMILY_DECLARATIONS as declarations

    maps: dict[str, Mapping[str, P7OperationHandler]] = {}
    for declaration in declarations:
        try:
            hooks = _FAMILY_HANDLER_SPECS[declaration.pack_family]
        except KeyError as exc:
            raise P7PackAdapterError(
                f"P7 family has no handler specification: {declaration.pack_family!r}"
            ) from exc
        maps[declaration.pack_family] = MappingProxyType({
            key: _bound_handler(key, declaration.input_mode, hooks) for key in declaration.operation_ids
        })
    return MappingProxyType(maps)


P7_FAMILY_HANDLER_MAPS = build_p7_family_handler_maps(P7_FAMILY_DECLARATIONS)


@dataclass(frozen=True)
class P7FamilyAdapter:
    """Resolve operation-specific hooks through one family-local map."""

    handlers: Mapping[str, P7OperationHandler]
    extract_columns: ColumnExtractor
    bounded_checks: _BoundedChecks | None = None

    def bounded_input_validator(self, operation_id: str) -> FrameRequestValidator | None:
        if isinstance(self.bounded_checks, Mapping):
            return self.bounded_checks.get(operation_id)
        return self.bounded_checks

    def _handler(self, operation_id: object) -> P7OperationHandler:
        if type(operation_id) is not str:
            raise P7PackAdapterError("P7 operation_id must be a string")
        try:
            return self.handlers[operation_id]
        except KeyError as exc:
            raise P7PackAdapterError(
                f"P7 family has no handler for operation: {operation_id!r}"
            ) from exc

    def validate_request(self, request: Request) -> Request:
        if not isinstance(request, Mapping):
            raise P7PackAdapterError("P7 pack request must be an object")
        return self._handler(request.get("operation_id")).validate_request(request)

    def execute(self, frame: pd.DataFrame | None, request: Request) -> Result:
        return self._handler(request.get("operation_id")).execute(frame, request)

    def validate_result(self, result: Result) -> None:
        self._handler(result.get("operation_id")).validate_result(result)

    def validate_frame_request(self, frame: pd.DataFrame | None, request: Request) -> None:
        self._handler(request.get("operation_id")).validate_frame_request(frame, request)


def _build_family_adapters() -> Mapping[str, P7FamilyAdapter]:
    return {
        family.pack_family: P7FamilyAdapter(
            P7_FAMILY_HANDLER_MAPS[family.pack_family],
            partial(_generic_columns, option_column_fields=family.option_column_fields)
            if family.consumes_input_frame else _no_columns,
            _FAMILY_HANDLER_SPECS[family.pack_family].inputs,
        )
        for family in P7_FAMILY_DECLARATIONS
    }


P7_FAMILY_ADAPTERS = _build_family_adapters()


def p7_family_adapter(pack_family: str) -> P7FamilyAdapter:
    try:
        return P7_FAMILY_ADAPTERS[pack_family]
    except KeyError as exc:
        raise P7PackAdapterError(
            f"P7 pack family has no typed adapter: {pack_family!r}"
        ) from exc


__all__ = [
    "P7FamilyAdapter",
    "P7OperationHandler",
    "P7PackAdapterError",
    "P7_FAMILY_ADAPTERS",
    "P7_FAMILY_HANDLER_MAPS",
    "p7_family_adapter",
]
